import ipaddress
import re
import urllib.parse
from aqt import mw
from aqt.qt import *
from ..logger import companion_logger

_EXPLICIT_SCHEME_RE = re.compile(r"^(?:https?|about|file|chrome|data|ftp|mailto):", re.IGNORECASE)
_LOCALHOST_RE = re.compile(r"^localhost(?::\d+)?(?:/.*)?$", re.IGNORECASE)
_DOMAIN_HOST_RE = re.compile(r"^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,}(?::\d+)?$")

_SEARCH_PRESETS = {
    "Google": "https://www.google.com/search?q=",
    "DuckDuckGo": "https://duckduckgo.com/?q=",
    "Bing": "https://www.bing.com/search?q=",
}


def resolve_address_bar_url(text, cfg=None):
    """Resolve address bar input into a navigable URL or search URL."""
    raw = (text or "").strip()
    if not raw:
        return None
    if _EXPLICIT_SCHEME_RE.match(raw):
        return raw
    if " " not in raw:
        if _LOCALHOST_RE.match(raw):
            return "http://" + raw
        host_port = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if host_port and not host_port.startswith("."):
            host_only = host_port
            if host_only.startswith("[") and "]" in host_only:
                host_only = host_only[1:host_only.index("]")]
            elif ":" in host_only:
                host_only = host_only.rsplit(":", 1)[0]
            try:
                ipaddress.ip_address(host_only)
                return "http://" + raw
            except ValueError:
                pass
            if _DOMAIN_HOST_RE.match(host_port):
                return "https://" + raw

    if cfg is None:
        cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
    engine = cfg.get("search_engine")
    custom_url = _SEARCH_PRESETS.get(engine)
    if not custom_url:
        custom_url = (cfg.get("custom_search_url") or "").strip() or _SEARCH_PRESETS["Google"]
    encoded = urllib.parse.quote(raw, safe="")
    if "%s" in custom_url:
        return custom_url.replace("%s", encoded)
    return custom_url + encoded


def patch(dock_web_view_mod):
    target_addon_id = dock_web_view_mod.__name__.split('.')[0]
    if getattr(dock_web_view_mod, "_companion_popup_nav_patched", False):
        companion_logger.log(f"[Popup Nav Patch] Already applied for {target_addon_id}; skipping.")
        return
    companion_logger.log("[Popup Nav Patch] Initiating popup navigation controls patch...")

    original_createWindow = dock_web_view_mod.CustomWebEnginePage.createWindow

    def new_createWindow(self, _type):
        new_page = original_createWindow(self, _type)

        try:
            dialog = getattr(mw, 'AnkiTerminator_new_dialog', None)
            if dialog is None:
                return new_page

            layout = dialog.layout()
            if layout is None:
                return new_page

            # Find the popup's web view first; never insert a nav bar whose
            # buttons would be dead.
            web_view = None
            for child in dialog.findChildren(dock_web_view_mod.CustomWebEngineView):
                web_view = child
                break
            if web_view is None:
                return new_page

            try:
                origin_url = self.url()
            except Exception:
                origin_url = QUrl()

            nav_widget = QWidget()
            nav_widget.setObjectName("companion_popup_nav")
            nav_widget.setMaximumHeight(30)
            nav_layout = QHBoxLayout(nav_widget)
            nav_layout.setContentsMargins(4, 2, 4, 2)
            nav_layout.setSpacing(3)

            btn_back = QPushButton(" < ")
            btn_forward = QPushButton(" > ")
            btn_reload = QPushButton(" R ")
            btn_home = QPushButton(" H ")

            address_bar = QLineEdit()
            address_bar.setPlaceholderText("URL or Search...")
            address_bar.setMinimumWidth(150)
            address_bar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            address_bar.setStyleSheet(
                "QLineEdit { border: 1px solid #555; border-radius: 4px; "
                "padding: 2px 6px; background: #2a2a2a; color: #eee; "
                "height: 20px; font-size: 13px; }"
            )

            nav_style = (
                "QPushButton { margin: 1px; padding: 1px; font-weight: bold; "
                "color: #2196F3; }"
            )
            for btn, tip in [
                (btn_back, "Back"),
                (btn_forward, "Forward"),
                (btn_reload, "Reload"),
                (btn_home, "Home"),
            ]:
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet(nav_style)
                btn.setToolTip(tip)

            nav_layout.addWidget(btn_back)
            nav_layout.addWidget(btn_forward)
            nav_layout.addWidget(btn_reload)
            nav_layout.addWidget(btn_home)
            nav_layout.addWidget(address_bar)

            # The target addon reuses one `mw.AnkiTerminator_new_dialog` for every popup it
            # opens, and only clears it when the sidebar closes. Inserting a fresh
            # nav bar per popup therefore stacked one more set of buttons, a line
            # edit and their signal closures onto the same layout for the lifetime
            # of the sidebar. Drop the previous bar first.
            for existing in dialog.findChildren(QWidget):
                if existing.objectName() == "companion_popup_nav":
                    layout.removeWidget(existing)
                    existing.setParent(None)
                    existing.deleteLater()
            conn_info = getattr(dialog, "_companion_popup_conn", None)
            if conn_info is not None:
                try:
                    old_web_view, old_conn = conn_info
                    old_web_view.urlChanged.disconnect(old_conn)
                except Exception:
                    pass
                try:
                    dialog._companion_popup_conn = None
                except Exception:
                    pass

            layout.insertWidget(0, nav_widget)

            def navigate_address(text):
                url_str = resolve_address_bar_url(text)
                if not url_str:
                    return
                web_view.load(QUrl(url_str))

            btn_back.clicked.connect(web_view.back)
            btn_forward.clicked.connect(web_view.forward)
            btn_reload.clicked.connect(web_view.reload)
            # Home returns to the page that opened this popup (not a second
            # reload button). Disabled when there is no originating URL.
            if origin_url is not None and origin_url.isValid() and origin_url.toString() not in ("", "about:blank"):
                btn_home.clicked.connect(lambda: web_view.load(origin_url))
            else:
                btn_home.setEnabled(False)
                btn_home.setToolTip("No originating page")

            def on_return_pressed():
                if address_bar.hasFocus():
                    navigate_address(address_bar.text())

            address_bar.returnPressed.connect(on_return_pressed)

            def _on_url_changed(u):
                try:
                    address_bar.setText(u.toString())
                except RuntimeError:
                    pass

            conn = web_view.urlChanged.connect(_on_url_changed)
            try:
                dialog._companion_popup_conn = (web_view, conn)
            except Exception:
                pass

            companion_logger.log("[Popup Nav Patch] Injected navigation controls into popup window.")
        except Exception as e:
            companion_logger.log(f"[Popup Nav Patch] Failed to inject nav controls: {e}")

        return new_page

    dock_web_view_mod.CustomWebEnginePage.createWindow = new_createWindow
    dock_web_view_mod._companion_popup_nav_patched = True
    companion_logger.log("[Popup Nav Patch] Successfully patched CustomWebEnginePage.createWindow.")
