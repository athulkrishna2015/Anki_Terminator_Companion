import urllib.parse
from aqt import mw
from aqt.qt import *
from ..logger import companion_logger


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
            for btn in [btn_back, btn_forward, btn_reload, btn_home]:
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet(nav_style)
                btn.setToolTip("Browser Navigation")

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
                if not text.strip():
                    return
                if "." in text and " " not in text:
                    url_str = text if text.startswith(("http://", "https://")) else "https://" + text
                else:
                    cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
                    presets = {
                        "Google": "https://www.google.com/search?q=",
                        "DuckDuckGo": "https://duckduckgo.com/?q=",
                        "Bing": "https://www.bing.com/search?q=",
                    }
                    custom_url = presets.get(cfg.get("search_engine"), cfg.get("custom_search_url", "https://www.google.com/search?q="))
                    url_str = custom_url + urllib.parse.quote(text)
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

            conn = web_view.urlChanged.connect(lambda u: address_bar.setText(u.toString()))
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
