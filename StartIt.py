import sys
import os
import json
import uuid
import platform
import webbrowser
from pathlib import Path
from urllib.parse import urlparse
from functools import lru_cache
from PySide6 import QtCore, QtGui, QtWidgets, QtNetwork
from pynput.keyboard import GlobalHotKeys

APP_NAME = "QuickLaunch"
CONFIG_FILE = Path.home() / ".quicklaunch.json"

@lru_cache(maxsize=1024)
def is_probable_url(text: str) -> bool:
    if not text:
        return False
    text = text.strip()
    if text.startswith(("http://", "https://")):
        return True
    if text.startswith("www."):
        return True
    try:
        parsed = urlparse(text)
        return bool(parsed.scheme in ("http", "https") and parsed.netloc)
    except Exception:
        return False

@lru_cache(maxsize=1024)
def normalize_url(text: str) -> str:
    text = text.strip()
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("www."):
        return "https://" + text
    parsed = urlparse(text)
    if parsed.scheme == "" and parsed.netloc:
        return "https://" + text
    return text

_icon_cache = {}
_icon_provider = QtWidgets.QFileIconProvider()

def icon_for_url_fallback(fallback_style: QtWidgets.QStyle) -> QtGui.QIcon:
    cache_key = "url_fallback"
    if cache_key not in _icon_cache:
        ic = QtGui.QIcon.fromTheme("internet-web-browser")
        if not ic or ic.isNull():
            ic = fallback_style.standardIcon(QtWidgets.QStyle.SP_DriveNetIcon)
        _icon_cache[cache_key] = ic
    return _icon_cache[cache_key]

def icon_for_path(path: str) -> QtGui.QIcon:
    if not path:
        return QtGui.QIcon()
    if path in _icon_cache:
        return _icon_cache[path]
    p = Path(path)
    if p.exists():
        icon = _icon_provider.icon(QtCore.QFileInfo(path))
    elif p.is_dir() or (not p.suffix and ("\\" in path or "/" in path)):
        icon = _icon_provider.icon(QtWidgets.QFileIconProvider.Folder)
    else:
        icon = _icon_provider.icon(QtCore.QFileInfo(path))
    if len(_icon_cache) < 500:
        _icon_cache[path] = icon
    return icon

def open_target(item):
    kind = item["kind"]
    target = item["target"]
    if kind == "url":
        webbrowser.open(target)
        return
    url = QtCore.QUrl.fromLocalFile(target)
    QtGui.QDesktopServices.openUrl(url)

def show_in_folder(target_path: str):
    system = platform.system().lower()
    if system.startswith("win"):
        if os.path.isfile(target_path):
            os.spawnl(os.P_NOWAIT, "C:\\Windows\\explorer.exe", "explorer", "/select,", target_path)
        else:
            os.startfile(target_path)
    elif system.startswith("darwin"):
        try:
            from subprocess import run
            run(["open", "-R", target_path])
        except Exception:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.dirname(target_path)))
    else:
        parent = target_path if os.path.isdir(target_path) else os.path.dirname(target_path)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(parent))

class FlowLayout(QtWidgets.QLayout):
    def __init__(self, parent=None, margin=8, hspacing=8, vspacing=8):
        super().__init__(parent)
        self._items = []
        self._hspace = hspacing
        self._vspace = vspacing
        self._cached_size = None
        self._cached_rect = None
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)
        self._invalidate_cache()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self._invalidate_cache()
            return item
        return None

    def _invalidate_cache(self):
        self._cached_size = None
        self._cached_rect = None

    def expandingDirections(self):
        return QtCore.Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.doLayout(QtCore.QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self.doLayout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        if self._cached_size is not None:
            return self._cached_size
        size = QtCore.QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QtCore.QSize(margins.left() + margins.right(),
                             margins.top() + margins.bottom())
        self._cached_size = size
        return size

    def doLayout(self, rect, testOnly):
        if testOnly and self._cached_rect == rect:
            return self._cached_rect.height()
        x = rect.x()
        y = rect.y()
        lineHeight = 0
        for item in self._items:
            wid = item.widget()
            spaceX = self._hspace
            spaceY = self._vspace
            nextX = x + item.sizeHint().width() + spaceX
            if nextX - spaceX > rect.right() and lineHeight > 0:
                x = rect.x()
                y = y + lineHeight + spaceY
                nextX = x + item.sizeHint().width() + spaceX
                lineHeight = 0
            if not testOnly:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), item.sizeHint()))
            x = nextX
            lineHeight = max(lineHeight, item.sizeHint().height())
        height = y + lineHeight - rect.y()
        if testOnly:
            self._cached_rect = rect
        return height

def gen_id():
    return uuid.uuid4().hex

DEFAULT_CONFIG = {
    "version": 1,
    "theme": "dark",
    "view": "grid",
    "tabs": [
        {"id": "default", "name": "Загальне"}
    ],
    "items": [],
    "hotkey": "Ctrl+Shift+L",
    "last_tab_id": None
}

class LauncherModel(QtCore.QObject):
    changed = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.data = {}
        self._items_cache = {}
        self._tabs_cache = None
        self.load()

    def _invalidate_caches(self):
        self._items_cache.clear()
        self._tabs_cache = None

    def load(self):
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                    self.data = json.load(f)
            except Exception:
                self.data = DEFAULT_CONFIG.copy()
        else:
            self.data = DEFAULT_CONFIG.copy()

        if "tabs" not in self.data or not self.data["tabs"]:
            self.data["tabs"] = DEFAULT_CONFIG["tabs"].copy()
        if "items" not in self.data:
            self.data["items"] = []
        if "theme" not in self.data:
            self.data["theme"] = "dark"
        if "view" not in self.data:
            self.data["view"] = "grid"
        if "hotkey" not in self.data:
            self.data["hotkey"] = "Ctrl+Shift+L"
        if "last_tab_id" not in self.data:
            self.data["last_tab_id"] = None

    def save(self):
        try:
            with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def tabs(self):
        if self._tabs_cache is None:
            self._tabs_cache = list(self.data["tabs"])
        return self._tabs_cache

    def get_tab(self, tab_id):
        for t in self.tabs():
            if t["id"] == tab_id:
                return t
        return None

    def add_tab(self, name: str) -> str:
        tid = gen_id()
        self.data["tabs"].append({"id": tid, "name": name})
        self._invalidate_caches()
        self.changed.emit()
        return tid

    def rename_tab(self, tab_id: str, new_name: str):
        t = self.get_tab(tab_id)
        if t:
            t["name"] = new_name
            self._invalidate_caches()
            self.changed.emit()

    def delete_tab(self, tab_id: str):
        self.data["tabs"] = [t for t in self.data["tabs"] if t["id"] != tab_id]
        self.data["items"] = [it for it in self.data["items"] if it["tab_id"] != tab_id]
        self._invalidate_caches()
        self.changed.emit()

    def items_in_tab(self, tab_id: str):
        if tab_id not in self._items_cache:
            self._items_cache[tab_id] = [it for it in self.data["items"] if it["tab_id"] == tab_id]
        return self._items_cache[tab_id]

    def add_item(self, tab_id: str, name: str, kind: str, target: str) -> str:
        iid = gen_id()
        item = {
            "id": iid, "name": name, "kind": kind, "target": target, "tab_id": tab_id
        }
        self.data["items"].append(item)
        if tab_id in self._items_cache:
            self._items_cache[tab_id].append(item)
        self.changed.emit()
        return iid

    def get_item(self, item_id: str):
        for it in self.data["items"]:
            if it["id"] == item_id:
                return it
        return None

    def rename_item(self, item_id: str, new_name: str):
        it = self.get_item(item_id)
        if it:
            it["name"] = new_name
            self._invalidate_caches()
            self.changed.emit()

    def edit_item_target(self, item_id: str, new_kind: str, new_target: str):
        it = self.get_item(item_id)
        if it:
            it["kind"] = new_kind
            it["target"] = new_target
            self._invalidate_caches()
            self.changed.emit()

    def move_item(self, item_id: str, new_tab_id: str):
        it = self.get_item(item_id)
        if it:
            it["tab_id"] = new_tab_id
            self._invalidate_caches()
            self.changed.emit()

    def delete_item(self, item_id: str):
        self.data["items"] = [it for it in self.data["items"] if it["id"] != item_id]
        self._invalidate_caches()
        self.changed.emit()

    def reorder_items_in_tab(self, tab_id: str, ordered_ids: list):
        items_map = {it["id"]: it for it in self.data["items"]}
        tab_items = [it for it in self.data["items"] if it["tab_id"] == tab_id]
        other_items = [it for it in self.data["items"] if it["tab_id"] != tab_id]
        reordered_tab_items = []
        for item_id in ordered_ids:
            if item_id in items_map and items_map[item_id]["tab_id"] == tab_id:
                reordered_tab_items.append(items_map[item_id])
        existing_ids = set(ordered_ids)
        for it in tab_items:
            if it["id"] not in existing_ids:
                reordered_tab_items.append(it)
        self.data["items"] = other_items + reordered_tab_items
        self._invalidate_caches()
        self.changed.emit()

    def theme(self):
        return self.data.get("theme", "dark")

    def set_theme(self, theme: str):
        self.data["theme"] = theme
        self.changed.emit()

    def view(self):
        return self.data.get("view", "grid")

    def set_view(self, view: str):
        self.data["view"] = view
        self.changed.emit()

    def hotkey(self):
        return self.data.get("hotkey", "Ctrl+Shift+L")

    def set_hotkey(self, key: str):
        self.data["hotkey"] = key
        self.changed.emit()

    def last_tab_id(self):
        return self.data.get("last_tab_id", None)

    def set_last_tab(self, tab_id: str):
        self.data["last_tab_id"] = tab_id


class LauncherButton(QtWidgets.QToolButton):
    requestRename = QtCore.Signal(str)
    requestEditTarget = QtCore.Signal(str)
    requestDelete = QtCore.Signal(str)
    requestMoveToTab = QtCore.Signal(str, str)

    def __init__(self, item: dict, model: LauncherModel, parent=None):
        super().__init__(parent)
        self.item = item
        self.model = model
        self._favicon_reply = None
        self.setToolButtonStyle(QtCore.Qt.ToolButtonTextUnderIcon)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self.setIconSize(QtCore.QSize(32, 32))
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.setMinimumWidth(96)
        self.setAcceptDrops(False)
        self.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_FileIcon))
        self.clicked.connect(self.on_clicked)
        self.update_from_item()

    def update_from_item(self):
        full_name = self.item["name"]
        display_name = full_name[:9] + "..." if len(full_name) > 9 else full_name
        self.setText(display_name)
        if self.item["kind"] == "url":
            self.setIcon(icon_for_url_fallback(self.style()))
            QtCore.QTimer.singleShot(100, lambda: self._fetch_favicon(self.item["target"]))
        else:
            icon = icon_for_path(self.item["target"])
            if not icon.isNull():
                self.setIcon(icon)

    def _fetch_favicon(self, url: str):
        if self._favicon_reply is not None:
            return
        app = QtWidgets.QApplication.instance()
        if not hasattr(app, 'networkAccessManager'):
            return
        manager = app.networkAccessManager
        parsed = urlparse(url)
        domain = parsed.netloc or "example.com"
        favicon_cache_key = f"favicon_{domain}"
        if favicon_cache_key in _icon_cache:
            self.setIcon(_icon_cache[favicon_cache_key])
            return
        favicon_url = f"https://www.google.com/s2/favicons?domain={domain}&sz=32"
        req = QtNetwork.QNetworkRequest(QtCore.QUrl(favicon_url))
        req.setRawHeader(b"User-Agent", b"QuickLaunch/1.0")
        self._favicon_reply = manager.get(req)
        self._favicon_reply.finished.connect(self._on_favicon_downloaded)

    def _on_favicon_downloaded(self):
        try:
            reply = self._favicon_reply
            if not reply or reply.error() != QtNetwork.QNetworkReply.NoError:
                return
            data = reply.readAll()
            pixmap = QtGui.QPixmap()
            if pixmap.loadFromData(data) and not pixmap.isNull():
                icon = QtGui.QIcon(pixmap)
                self.setIcon(icon)
                parsed = urlparse(self.item["target"])
                domain = parsed.netloc or "example.com"
                favicon_cache_key = f"favicon_{domain}"
                if len(_icon_cache) < 500:
                    _icon_cache[favicon_cache_key] = icon
        except Exception:
            pass
        finally:
            if self._favicon_reply:
                self._favicon_reply.deleteLater()
                self._favicon_reply = None

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            self._start_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not (event.buttons() & QtCore.Qt.LeftButton):
            return
        if not hasattr(self, "_start_pos"):
            return
        if (event.position().toPoint() - self._start_pos).manhattanLength() < QtWidgets.QApplication.startDragDistance():
            return
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()
        mime.setData("application/x-launcher-item-id", self.item["id"].encode())
        drag.setMimeData(mime)
        pixmap = self.grab()
        drag.setPixmap(pixmap)
        drag.setHotSpot(event.position().toPoint())
        drag.exec(QtCore.Qt.MoveAction)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        menu = QtWidgets.QMenu(self)
        act_open = menu.addAction("Відкрити")
        act_show = menu.addAction("Показати в папці")
        menu.addSeparator()
        act_ren = menu.addAction("Перейменувати")
        act_edit = menu.addAction("Змінити шлях/URL")
        submenu_move = menu.addMenu("Перемістити у вкладку")
        submenu_move.setObjectName("moveSubmenu")
        menu.addSeparator()
        act_del = menu.addAction("Видалити")

        def on_about_to_show():
            submenu_move.clear()
            for t in self.model.tabs():
                action = submenu_move.addAction(t["name"])
                action.setData(t["id"])

        menu.aboutToShow.connect(on_about_to_show)
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen == act_open:
            open_target(self.item)
        elif chosen == act_show:
            if self.item["kind"] == "url":
                webbrowser.open(self.item["target"])
            else:
                show_in_folder(self.item["target"])
        elif chosen == act_ren:
            self.requestRename.emit(self.item["id"])
        elif chosen == act_edit:
            self.requestEditTarget.emit(self.item["id"])
        elif chosen == act_del:
            self.requestDelete.emit(self.item["id"])
        elif chosen in [action for action in submenu_move.actions()]:
            tab_id = chosen.data()
            self.requestMoveToTab.emit(self.item["id"], tab_id)

    def on_clicked(self):
        open_target(self.item)

    def is_deleted(self) -> bool:
        try:
            self.objectName()
            return False
        except RuntimeError:
            return True


class TabPage(QtWidgets.QWidget):
    droppedItems = QtCore.Signal(list)

    def __init__(self, model: LauncherModel, main_window, parent=None):
        super().__init__(parent)
        self.model = model
        self.main_window = main_window
        self.setAcceptDrops(True)
        self.layout = FlowLayout(self, margin=8, hspacing=8, vspacing=8)
        self.setLayout(self.layout)
        self.hint = QtWidgets.QLabel("Перетягніть сюди файли, папки або URL")
        self.hint.setStyleSheet("color: palette(mid); font-style: italic;")
        self.hint.setAlignment(QtCore.Qt.AlignCenter)
        self.hint.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self._empty_placeholder = QtWidgets.QWidget(self)
        ph_layout = QtWidgets.QVBoxLayout(self._empty_placeholder)
        ph_layout.setContentsMargins(0, 16, 0, 0)
        ph_layout.addWidget(self.hint)
        self.layout.addWidget(self._empty_placeholder)

    def refresh_empty_placeholder(self):
        visible_buttons = any(isinstance(self.layout.itemAt(i).widget(), LauncherButton)
                              for i in range(self.layout.count()))
        self._empty_placeholder.setVisible(not visible_buttons)

    def add_button_widget(self, btn: LauncherButton):
        self.layout.addWidget(btn)
        self.refresh_empty_placeholder()

    def clear_buttons(self):
        for i in reversed(range(self.layout.count())):
            w = self.layout.itemAt(i).widget()
            if isinstance(w, LauncherButton):
                if w._favicon_reply:
                    w._favicon_reply.abort()
                    w._favicon_reply.deleteLater()
                w.setParent(None)
                w.deleteLater()
        self.refresh_empty_placeholder()

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        menu = QtWidgets.QMenu(self)
        act_file = menu.addAction("Додати файл")
        act_folder = menu.addAction("Додати папку")
        act_url = menu.addAction("Додати URL")
        action = menu.exec(event.globalPos())
        if action == act_file:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Оберіть файл")
            if path:
                name = os.path.basename(path)
                tab_id = self.main_window._current_tab_id()
                if tab_id:
                    self.main_window.model.add_item(tab_id, name, "file", path)
                    self.main_window.model.save()
                    btn = self.main_window._create_button_for_item({
                        "id": gen_id(), "name": name, "kind": "file", "target": path, "tab_id": tab_id
                    })
                    self.add_button_widget(btn)
        elif action == act_folder:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Оберіть папку")
            if path:
                name = os.path.basename(path)
                tab_id = self.main_window._current_tab_id()
                if tab_id:
                    self.main_window.model.add_item(tab_id, name, "folder", path)
                    self.main_window.model.save()
                    btn = self.main_window._create_button_for_item({
                        "id": gen_id(), "name": name, "kind": "folder", "target": path, "tab_id": tab_id
                    })
                    self.add_button_widget(btn)
        elif action == act_url:
            url, ok = QtWidgets.QInputDialog.getText(self, "Новий URL", "Введіть URL:")
            if ok and url.strip():
                url = normalize_url(url.strip())
                parsed = urlparse(url)
                name = parsed.netloc or "Без назви"
                tab_id = self.main_window._current_tab_id()
                if tab_id:
                    self.main_window.model.add_item(tab_id, name, "url", url)
                    self.main_window.model.save()
                    btn = self.main_window._create_button_for_item({
                        "id": gen_id(), "name": name, "kind": "url", "target": url, "tab_id": tab_id
                    })
                    self.add_button_widget(btn)


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, model: LauncherModel, parent=None):
        super().__init__(parent)
        self.model = model
        self.setWindowTitle("Налаштування")
        self.setModal(True)
        self.resize(300, 200)
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout()

        self.theme_combo = QtWidgets.QComboBox()
        self.theme_combo.addItems(["dark", "light"])
        self.theme_combo.setCurrentText(self.model.theme())

        self.view_combo = QtWidgets.QComboBox()
        self.view_combo.addItems(["grid", "NoText"])
        self.view_combo.setCurrentText(self.model.view())

        self.hotkey_edit = QtWidgets.QLineEdit(self.model.hotkey())
        self.hotkey_edit.setPlaceholderText("Ctrl+Shift+L")

        layout.addRow("Тема:", self.theme_combo)
        layout.addRow("Вигляд:", self.view_combo)
        layout.addRow("Гаряча клавіша:", self.hotkey_edit)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addRow(buttons)
        self.setLayout(layout)

    def get_settings(self):
        return {
            "theme": self.theme_combo.currentText().strip(),
            "view": self.view_combo.currentText().strip(),
            "hotkey": self.hotkey_edit.text().strip()
        }


class MainWindow(QtWidgets.QMainWindow):
    globalHotkeyPressed = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowStaysOnTopHint)
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(620, 300)
        self.resize(620, 300)
        self.setAcceptDrops(True)
        self.model = LauncherModel()
        self.hotkey_listener = None
        self._rebuild_pending = False
        self._filter_timer = QtCore.QTimer()
        self._filter_timer.setSingleShot(True)
        self._filter_timer.timeout.connect(self._apply_filter_delayed)

        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            QtWidgets.QMessageBox.critical(None, "Помилка", "Системний трей не підтримується.")
            sys.exit(1)

        app = QtWidgets.QApplication.instance()
        if not hasattr(app, "networkAccessManager"):
            app.networkAccessManager = QtNetwork.QNetworkAccessManager(app)

        self._setup_ui()
        self._connect_signals()
        self._apply_theme(self.model.theme())
        self._apply_view(self.model.view())
        self._rebuild_tabs()

        self.tray_icon = QtWidgets.QSystemTrayIcon(self)
        self.tray_icon.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ComputerIcon))
        self.tray_icon.setToolTip(APP_NAME)
        self.tray_menu = QtWidgets.QMenu()
        self.act_show = self.tray_menu.addAction("Показати")
        self.act_show.triggered.connect(self.show_window)
        self.act_settings = self.tray_menu.addAction("Налаштування")
        self.act_settings.triggered.connect(self.show_settings)
        self.tray_menu.addSeparator()
        self.act_quit = self.tray_menu.addAction("Вийти")
        self.act_quit.triggered.connect(self.quit_app)
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(self._tray_activated)
        self.tray_icon.show()

        self.globalHotkeyPressed.connect(self.toggle_window)
        self.setup_global_hotkeys()
        self.hide()

    def format_hotkey_for_pynput(self, key_combo: str) -> str:
        parts = key_combo.lower().split('+')
        formatted_parts = [f'<{part.strip()}>' if part.strip() in ('ctrl', 'alt', 'shift', 'cmd', 'meta')
                           else part.strip() for part in parts]
        return '+'.join(formatted_parts)

    def on_hotkey_activated(self):
        self.globalHotkeyPressed.emit()

    def setup_global_hotkeys(self):
        self.stop_global_hotkeys()
        configurable_hotkey = self.format_hotkey_for_pynput(self.model.hotkey())
        hotkeys = {configurable_hotkey: self.on_hotkey_activated}
        try:
            self.hotkey_listener = GlobalHotKeys(hotkeys)
            self.hotkey_listener.start()
            self.statusBar().showMessage(f"Гаряча клавіша активована: {self.model.hotkey()}", 3000)
        except Exception as e:
            self.statusBar().showMessage(f"Помилка налаштування гарячих клавіш: {e}", 5000)

    def stop_global_hotkeys(self):
        if self.hotkey_listener:
            self.hotkey_listener.stop()
            self.hotkey_listener = None

    def toggle_window(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_window()

    def show_window(self):
        self.setWindowState((self.windowState() & ~QtCore.Qt.WindowMinimized) | QtCore.Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()
        self._update_window_height()

    def _tray_activated(self, reason):
        if reason in (QtWidgets.QSystemTrayIcon.Trigger, QtWidgets.QSystemTrayIcon.DoubleClick):
            self.toggle_window()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        tab_id = self._current_tab_id()
        if tab_id:
            self.model.set_last_tab(tab_id)
        self.model.save()
        event.ignore()
        self.hide()

    def quit_app(self):
        self.stop_global_hotkeys()
        self.model.save()
        QtWidgets.QApplication.instance().quit()

    def show_settings(self):
        dialog = SettingsDialog(self.model, self)
        if dialog.exec() == QtWidgets.QDialog.Accepted:
            settings = dialog.get_settings()
            should_restart_hotkeys = False
            if settings["theme"] != self.model.theme():
                self.model.set_theme(settings["theme"])
                self._apply_theme(settings["theme"])
            if settings["view"] != self.model.view():
                self.model.set_view(settings["view"])
                self._apply_view(settings["view"])
            new_hotkey = settings["hotkey"]
            if new_hotkey.lower() != self.model.hotkey().lower():
                self.model.set_hotkey(new_hotkey)
                should_restart_hotkeys = True
            self.model.save()
            if should_restart_hotkeys:
                self.setup_global_hotkeys()

    def _setup_ui(self):
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QHBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(6)
        content_widget = QtWidgets.QWidget()
        v_layout = QtWidgets.QVBoxLayout(content_widget)
        v_layout.setContentsMargins(0, 0, 0, 0)
        v_layout.setSpacing(6)
        top_bar = QtWidgets.QHBoxLayout()
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("Пошук ярликів…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(32)
        self.btn_settings = QtWidgets.QPushButton("Налаштування")
        self.btn_settings.setFixedHeight(32)
        top_bar.addWidget(self.search, 1)
        top_bar.addStretch(0)
        top_bar.addWidget(self.btn_settings)
        v_layout.addLayout(top_bar)
        self.stacked_widget = QtWidgets.QStackedWidget()
        v_layout.addWidget(self.stacked_widget, 1)
        self.list_widget = QtWidgets.QListWidget()
        self.list_widget.setFixedWidth(150)
        self.list_widget.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        main_layout.addWidget(content_widget, 1)
        main_layout.addWidget(self.list_widget)
        self.setStatusBar(QtWidgets.QStatusBar())
        self.btn_settings.clicked.connect(self.show_settings)

    def _list_widget_context_menu(self, pos: QtCore.QPoint):
        item = self.list_widget.itemAt(pos)
        if not item or item.data(QtCore.Qt.UserRole) == "add_new":
            return
        menu = QtWidgets.QMenu(self)
        act_rename = menu.addAction("Перейменувати")
        act_delete = menu.addAction("Видалити")
        action = menu.exec(self.list_widget.mapToGlobal(pos))
        if action == act_rename:
            self._rename_current_tab()
        elif action == act_delete:
            self._delete_current_tab()

    def _connect_signals(self):
        self.model.changed.connect(self._on_model_changed)
        self.search.textChanged.connect(self._on_search_text_changed)
        self.list_widget.currentRowChanged.connect(self._on_tab_changed)
        self.list_widget.customContextMenuRequested.connect(self._list_widget_context_menu)

    def _on_search_text_changed(self, text):
        self._filter_timer.stop()
        self._filter_timer.start(300)

    def _apply_filter_delayed(self):
        self._apply_filter(self.search.text())

    def _on_tab_changed(self, index: int):
        if index < 0:
            return
        item = self.list_widget.item(index)
        if not item:
            return
        if item.data(QtCore.Qt.UserRole) == "add_new":
            self._add_tab_dialog()
            return
        self.stacked_widget.setCurrentIndex(index)
        tab_id = self._tab_id_by_index(index)
        if tab_id:
            self.model.set_last_tab(tab_id)
        QtCore.QTimer.singleShot(10, self._update_window_height)

    def _apply_theme(self, theme: str):
        app = QtWidgets.QApplication.instance()
        app.setStyle("Fusion")
        pal = QtGui.QPalette()
        if theme == "dark":
            pal.setColor(QtGui.QPalette.Window, QtGui.QColor(37, 37, 38))
            pal.setColor(QtGui.QPalette.WindowText, QtGui.QColor(232, 232, 232))
            pal.setColor(QtGui.QPalette.Base, QtGui.QColor(30, 30, 30))
            pal.setColor(QtGui.QPalette.AlternateBase, QtGui.QColor(45, 45, 48))
            pal.setColor(QtGui.QPalette.ToolTipBase, QtGui.QColor(255, 255, 220))
            pal.setColor(QtGui.QPalette.ToolTipText, QtGui.QColor(37, 37, 38))
            pal.setColor(QtGui.QPalette.Text, QtGui.QColor(232, 232, 232))
            pal.setColor(QtGui.QPalette.Button, QtGui.QColor(45, 45, 48))
            pal.setColor(QtGui.QPalette.ButtonText, QtGui.QColor(232, 232, 232))
            pal.setColor(QtGui.QPalette.BrightText, QtCore.Qt.red)
            pal.setColor(QtGui.QPalette.Highlight, QtGui.QColor(45, 140, 240))
            pal.setColor(QtGui.QPalette.HighlightedText, QtCore.Qt.white)
            menu_style = """
                QMenu {
                    background-color: #252526; color: #E8E8E8;
                    border: 1px solid #444;
                }
                QMenu::item:selected {
                    background-color: #2D8AE0; color: white;
                }
            """
        else:
            pal = app.style().standardPalette()
            pal.setColor(QtGui.QPalette.Window, QtGui.QColor(240, 240, 240))
            pal.setColor(QtGui.QPalette.WindowText, QtGui.QColor(0, 0, 0))
            pal.setColor(QtGui.QPalette.Base, QtGui.QColor(255, 255, 255))
            pal.setColor(QtGui.QPalette.Text, QtGui.QColor(0, 0, 0))
            pal.setColor(QtGui.QPalette.Button, QtGui.QColor(240, 240, 240))
            pal.setColor(QtGui.QPalette.ButtonText, QtGui.QColor(0, 0, 0))
            pal.setColor(QtGui.QPalette.Highlight, QtGui.QColor(0, 120, 215))
            pal.setColor(QtGui.QPalette.HighlightedText, QtCore.Qt.white)
            menu_style = """
                QMenu {
                    background-color: white;
                    color: black;
                    border: 1px solid #ccc;
                }
                QMenu::item:selected {
                    background-color: #0078D7; color: white;
                }
            """
        app.setPalette(pal)
        app.setStyleSheet(menu_style)
        self.statusBar().showMessage("Тема: " + ("Темна" if theme == "dark" else "Світла"), 2000)

    def _apply_view(self, view: str):
        for i in range(self.stacked_widget.count()):
            page = self.stacked_widget.widget(i)
            if not isinstance(page, TabPage):
                continue
            for idx in range(page.layout.count()):
                w = page.layout.itemAt(idx).widget()
                if isinstance(w, LauncherButton):
                    if view == "grid":
                        w.setToolButtonStyle(QtCore.Qt.ToolButtonTextUnderIcon)
                        w.setIconSize(QtCore.QSize(32, 32))
                        w.setMinimumWidth(96)
                        full_name = w.item["name"]
                        w.setText(full_name[:9] + "..." if len(full_name) > 9 else full_name)
                        w.setToolTip("")
                    else:
                        w.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                        w.setIconSize(QtCore.QSize(24, 24))
                        w.setMinimumWidth(40)
                        w.setText("")
                        w.setToolTip(w.item["name"])
                    w.update()
        self.statusBar().showMessage("Вигляд: " + ("З підписами" if view == "grid" else "Тільки іконки"), 2000)

    def _rebuild_tabs(self):
        if self._rebuild_pending:
            return
        self._rebuild_pending = True
        QtCore.QTimer.singleShot(0, self._do_rebuild_tabs)

    def _do_rebuild_tabs(self):
        self._rebuild_pending = False
        current_view = self.model.view()
        self.list_widget.blockSignals(True)
        try:
            while self.stacked_widget.count() > 0:
                w = self.stacked_widget.widget(0)
                self.stacked_widget.removeWidget(w)
                if isinstance(w, TabPage):
                    w.clear_buttons()
                w.deleteLater()
            self.list_widget.clear()
            tabs = self.model.tabs()
            for t in tabs:
                page = TabPage(self.model, self)
                page.droppedItems.connect(lambda items, tab_id=t["id"]: self._handle_drop(items, tab_id))
                self.stacked_widget.addWidget(page)
                list_item = QtWidgets.QListWidgetItem(t["name"])
                list_item.setData(QtCore.Qt.UserRole, t["id"])
                self.list_widget.addItem(list_item)
            add_item = QtWidgets.QListWidgetItem("+ Додати")
            add_item.setData(QtCore.Qt.UserRole, "add_new")
            self.list_widget.addItem(add_item)
            last_tab_id = self.model.last_tab_id()
            current_idx = 0
            for i, t in enumerate(tabs):
                if last_tab_id == t["id"]:
                    current_idx = i
                    break
            if self.stacked_widget.count() > current_idx:
                self.list_widget.setCurrentRow(current_idx)
                self.stacked_widget.setCurrentIndex(current_idx)
            for i, tab in enumerate(tabs):
                page = self.stacked_widget.widget(i)
                if isinstance(page, TabPage):
                    items = self.model.items_in_tab(tab["id"])
                    for it in items:
                        btn = self._create_button_for_item(it)
                        if current_view == "NoText":
                            btn.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                            btn.setIconSize(QtCore.QSize(24, 24))
                            btn.setText("")
                            btn.setToolTip(it["name"])
                        page.add_button_widget(btn)
        finally:
            self.list_widget.blockSignals(False)
        self._apply_filter(self.search.text())
        QtCore.QTimer.singleShot(10, self._update_window_height)

    def _current_tab_id(self):
        idx = self.list_widget.currentRow()
        return self._tab_id_by_index(idx)

    def _create_button_for_item(self, it: dict) -> LauncherButton:
        btn = LauncherButton(it, self.model)
        btn.requestRename.connect(self._rename_item)
        btn.requestEditTarget.connect(self._edit_item_target)
        btn.requestDelete.connect(self._delete_item)
        btn.requestMoveToTab.connect(self._move_item_to_tab)
        return btn

    def _apply_filter(self, text: str):
        text = (text or "").strip().lower()
        for i in range(self.stacked_widget.count()):
            page = self.stacked_widget.widget(i)
            if not isinstance(page, TabPage):
                continue
            for idx in range(page.layout.count()):
                w = page.layout.itemAt(idx).widget()
                if isinstance(w, LauncherButton):
                    visible = (text in w.item["name"].lower()) or (text in w.item["target"].lower())
                    w.setVisible(visible)
            page.refresh_empty_placeholder()
        QtCore.QTimer.singleShot(10, self._update_window_height)

    def _handle_drop(self, items, tab_id: str):
        count = 0
        for it in items:
            self.model.add_item(tab_id, it["name"], it["kind"], it["target"])
            count += 1
        self.model.save()
        self.statusBar().showMessage(f"Додано {count} ярлик(и).", 2500)
        current_page = self.stacked_widget.currentWidget()
        if isinstance(current_page, TabPage) and self._tab_id_by_index(self.list_widget.currentRow()) == tab_id:
            for it in items:
                new_item = self.model.get_item(self.model.data["items"][-len(items) + items.index(it)]["id"])
                if new_item:
                    btn = self._create_button_for_item(new_item)
                    current_page.add_button_widget(btn)
        QtCore.QTimer.singleShot(10, self._update_window_height)

    def _on_model_changed(self):
        self._rebuild_tabs()

    def _add_tab_dialog(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Нова вкладка", "Назва вкладки:")
        if ok and name.strip():
            self.model.add_tab(name.strip())
            self.model.save()

    def _rename_current_tab(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        tab_name = item.text()
        new_name, ok = QtWidgets.QInputDialog.getText(self, "Перейменувати вкладку", "Нова назва:", text=tab_name)
        if ok and new_name.strip():
            tab_id = item.data(QtCore.Qt.UserRole)
            if tab_id:
                self.model.rename_tab(tab_id, new_name.strip())
                self.model.save()

    def _delete_current_tab(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        tab_id = item.data(QtCore.Qt.UserRole)
        if not tab_id:
            return
        tab_name = item.text()
        reply = QtWidgets.QMessageBox.question(
            self, "Видалити вкладку",
            f"Ви впевнені, що хочете видалити вкладку «{tab_name}»?\n"
            f"Усі ярлики цієї вкладки буде видалено без можливості відновлення."
        )
        if reply == QtWidgets.QMessageBox.Yes:
            self.model.delete_tab(tab_id)
            self.model.save()

    def _tab_id_by_index(self, idx: int):
        item = self.list_widget.item(idx)
        if item:
            data = item.data(QtCore.Qt.UserRole)
            if data != "add_new":
                return data
        return None

    def _rename_item(self, item_id: str):
        it = self.model.get_item(item_id)
        if not it:
            return
        new_name, ok = QtWidgets.QInputDialog.getText(self, "Перейменувати ярлик", "Нова назва:", text=it["name"])
        if ok and new_name.strip():
            self.model.rename_item(item_id, new_name.strip())
            self.model.save()

    def _edit_item_target(self, item_id: str):
        it = self.model.get_item(item_id)
        if not it:
            return
        kind_map = {"Файл": "file", "Папка": "folder", "URL": "url"}
        kind_menu = QtWidgets.QMenu(self)
        actions = {kind_menu.addAction(k): v for k, v in kind_map.items()}
        chosen = kind_menu.exec(QtGui.QCursor.pos())
        if chosen is None:
            return
        new_kind = actions[chosen]
        new_target = None
        if new_kind == "file":
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Оберіть файл")
            if path:
                new_target = path
        elif new_kind == "folder":
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Оберіть папку")
            if path:
                new_target = path
        elif new_kind == "url":
            url, ok = QtWidgets.QInputDialog.getText(self, "Новий URL", "Вставте посилання:", text=it["target"])
            if ok and url.strip():
                new_target = normalize_url(url.strip())
        if new_target:
            self.model.edit_item_target(item_id, new_kind, new_target)
            self.model.save()

    def _delete_item(self, item_id: str):
        it = self.model.get_item(item_id)
        if not it:
            return
        self.model.delete_item(item_id)
        self.model.save()

    def _move_item_to_tab(self, item_id: str, tab_id: str):
        self.model.move_item(item_id, tab_id)
        self.model.save()

    def _update_window_height(self):
        current_page = self.stacked_widget.currentWidget()
        if not isinstance(current_page, TabPage):
            return
        current_page.layout.update()
        current_page.layout.activate()
        QtWidgets.QApplication.instance().processEvents()
        layout_height = current_page.layout.heightForWidth(current_page.width())
        top_bar_height = 40
        status_height = self.statusBar().height() if self.statusBar().isVisible() else 0
        padding = 20
        total_height = layout_height + top_bar_height + status_height + padding
        min_height = 300
        new_height = max(min_height, int(total_height))
        if abs(self.height() - new_height) > 10:
            self.resize(self.width(), new_height)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        items = []
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                path = url.toLocalFile()
                if path:
                    if os.path.isdir(path):
                        items.append({"name": os.path.basename(path), "kind": "folder", "target": path})
                    elif os.path.isfile(path):
                        items.append({"name": os.path.basename(path), "kind": "file", "target": path})
        if mime.hasText():
            text = mime.text().strip()
            if is_probable_url(text):
                url = normalize_url(text)
                items.append({"name": urlparse(url).netloc, "kind": "url", "target": url})
        if items:
            self.show_window()
            tab_id = self._current_tab_id()
            if tab_id:
                self._handle_drop(items, tab_id)


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion("1.0 (Auto-Height)")
    app.setQuitOnLastWindowClosed(False)
    app.setAttribute(QtCore.Qt.AA_DontCreateNativeWidgetSiblings, True)
    app.networkAccessManager = QtNetwork.QNetworkAccessManager(app)
    cache = QtNetwork.QNetworkDiskCache()
    cache_dir = Path.home() / ".quicklaunch_cache"
    cache_dir.mkdir(exist_ok=True)
    cache.setCacheDirectory(str(cache_dir))
    cache.setMaximumCacheSize(50 * 1024 * 1024)
    app.networkAccessManager.setCache(cache)

    win = MainWindow()

    def handle_exception(exc_type, exc_value, exc_traceback):
        if not issubclass(exc_type, KeyboardInterrupt):
            print(f"Uncaught exception: {exc_type.__name__}: {exc_value}")

    sys.excepthook = handle_exception

    sys.exit(app.exec())


if __name__ == "__main__":
    main()