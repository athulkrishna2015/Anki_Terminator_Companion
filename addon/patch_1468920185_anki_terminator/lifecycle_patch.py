import importlib
from aqt import mw
from aqt.qt import *
from ..logger import companion_logger
import sys
import json
import os
import re
import base64
import time

def is_called_from_target_addon():
    try:
        frame = sys._getframe(1)
        while frame:
            module_name = frame.f_globals.get("__name__", "")
            if module_name.startswith("1468920185") or module_name.startswith("1448033349"):
                return True
            frame = frame.f_back
    except Exception:
        pass
    return False

def is_called_from_restore_clipboard():
    try:
        frame = sys._getframe(1)
        while frame:
            if frame.f_code.co_name == "restore_clipboard":
                return True
            frame = frame.f_back
    except Exception:
        pass
    return False

# The target add-on uses the system clipboard as a *transport* for the card
# prompt: it writes the card text, then select-all + paste + click send on
# timers, then restores the old clipboard. Intercepting those writes replaces
# the clipboard with our privacy-hinted QMimeData and schedules a second
# restore 1500ms later. Under load that second restore can land before the
# target's paste, so the user gets whatever was in the clipboard before, and
# the send button (still empty/disabled) never fires.
# Only intercept genuine copy-to-clipboard actions, never this send flow.
_TARGET_SEND_FRAMES = frozenset({
    "auto_click_v2", "auto_click_v3", "auto_click_v4",
    "auto_click", "handle_load_finished",
    "paste_from_clipboard", "paste_from_clipboard_02",
    "webaction_select_all", "restore_clipboard", "send_prompts",
})

def is_called_from_target_send_flow():
    try:
        frame = sys._getframe(1)
        while frame:
            if frame.f_code.co_name in _TARGET_SEND_FRAMES:
                return True
            frame = frame.f_back
    except Exception:
        pass
    return False

# Card media references inside field HTML (<img>, <video>, <audio>, <source>, poster).
_MEDIA_REF_RE = re.compile(r'''(?:src|poster)\s*=\s*(["'])(.*?)\1''', re.IGNORECASE)
# Cap per-file size so a stray huge video can't blow up memory.
_MEDIA_MAX_BYTES = 25 * 1024 * 1024

def extract_card_media(html_text):
    """Return base64 dicts for local media files referenced in card HTML.

    Only files that actually live in the collection's media folder are
    returned; remote URLs, data: URLs and missing files are skipped. Path
    traversal outside the media folder is rejected.
    """
    out = []
    if not isinstance(html_text, str):
        return out
    try:
        import mimetypes
        from urllib.parse import unquote
        media_dir = mw.col.media.dir()
        # realpath (not abspath) so a symlink inside the media folder cannot
        # smuggle a file from outside it into an AI prompt.
        media_root = os.path.realpath(media_dir)
    except Exception:
        return out
    seen_paths = set()
    total_bytes = 0
    for match in _MEDIA_REF_RE.finditer(html_text):
        try:
            raw = unquote(match.group(2).strip())
            if not raw or raw.startswith(("http://", "https://", "data:", "qrc:", "file://")):
                continue
            name = raw.split("?", 1)[0].split("#", 1)[0].lstrip("/")
            if not name:
                continue
            path = os.path.realpath(os.path.join(media_root, name))
            if os.path.commonpath([path, media_root]) != media_root:
                continue
            if not os.path.isfile(path):
                continue
            if path in seen_paths:
                continue
            seen_paths.add(path)
            size = os.path.getsize(path)
            if size == 0 or size > _MEDIA_MAX_BYTES or total_bytes + size > 50 * 1024 * 1024:
                continue
            total_bytes += size
            with open(path, "rb") as fh:
                data = fh.read()
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            out.append({
                "name": os.path.basename(name),
                "type": mime,
                "data": base64.b64encode(data).decode("ascii"),
            })
        except Exception:
            continue
    return out

def clone_mime_data(mime):
    if not mime:
        return None
    try:
        new_mime = QMimeData()
        for fmt in mime.formats():
            new_mime.setData(fmt, mime.data(fmt))
        return new_mime
    except Exception as e:
        companion_logger.log(f"[Clipboard Patch] Error cloning mime data: {e}")
    return None

def create_private_mime_data(text):
    mime = QMimeData()
    mime.setText(text)
    try:
        # Linux (Klipper, CopyQ, GPaste, etc.)
        mime.setData("x-kde-passwordManagerHint", QByteArray(b"secret"))
        
        # Windows / Office Clipboard / general hints
        mime.setData("ExcludeClipboardContentFromMonitorProcessing", QByteArray(b"true"))
        mime.setData("ClipboardViewerIgnoreFormat", QByteArray(b"true"))
        
        # macOS
        mime.setData("org.nspasteboard.TransientType", QByteArray(b"true"))
        mime.setData("org.nspasteboard.ConcealedType", QByteArray(b"true"))
        mime.setData("org.nspasteboard.AutoGeneratedType", QByteArray(b"true"))
    except Exception as e:
        companion_logger.log(f"[Clipboard Patch] Error setting privacy hints on QMimeData: {e}")
    return mime

def schedule_clipboard_restore(ai_text, backup_mime):
    def restore_clip():
        try:
            clipboard = QApplication.clipboard()
            if clipboard and clipboard.text() == ai_text:
                if backup_mime:
                    clipboard.setMimeData(backup_mime)
                    companion_logger.log("[Clipboard Patch] Restored previous clipboard content.")
                else:
                    clipboard.clear()
                    companion_logger.log("[Clipboard Patch] Cleared clipboard (no backup found).")
        except Exception as e:
            companion_logger.log(f"[Clipboard Patch] Error restoring clipboard: {e}")
            
    QTimer.singleShot(1500, restore_clip)

def patch(dock_web_view_mod):
    target_addon_id = dock_web_view_mod.__name__.split('.')[0]
    # These patches wrap QWebEnginePage.runJavaScript and QClipboard.setText.
    # Applying them twice would wrap our own wrapper, doubling every JS dispatch
    # and leaving the previous wrapper's closure chain alive.
    if getattr(dock_web_view_mod, "_companion_lifecycle_patched", False):
        companion_logger.log(f"[Lifecycle Patch] Already applied for {target_addon_id}; skipping.")
        return
    companion_logger.log(f"[Lifecycle Patch] Initiating Flicker-Free QStackedWidget and Response Monitor hooks for target {target_addon_id}...")

    # Hook QClipboard to backup and restore previous clipboard content when target addon copies
    if not hasattr(QClipboard, "_companion_patched"):
        original_setText = QClipboard.setText
        def patched_setText(self, text, mode=None):
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if cfg.get("enable_clipboard_clearing", True) and is_called_from_target_addon():
                if not is_called_from_restore_clipboard() and not is_called_from_target_send_flow():
                    current_mime = self.mimeData()
                    backup = clone_mime_data(current_mime)
                    companion_logger.log(f"[Clipboard Patch] Intercepted prompt copy (len={len(text)}). Applying privacy hints and scheduling restore.")
                    schedule_clipboard_restore(text, backup)
                    
                    private_mime = create_private_mime_data(text)
                    if mode is None:
                        return original_setMimeData(self, private_mime)
                    return original_setMimeData(self, private_mime, mode)
                else:
                    companion_logger.log(f"[Clipboard Patch] Skipping restore scheduling for target addon's own restore_clipboard call.")
                
            if mode is None:
                return original_setText(self, text)
            return original_setText(self, text, mode)
        
        QClipboard.setText = patched_setText

        original_setMimeData = QClipboard.setMimeData
        def patched_setMimeData(self, mime_data, mode=None):
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if cfg.get("enable_clipboard_clearing", True) and is_called_from_target_addon() and mime_data.hasText():
                if not is_called_from_restore_clipboard() and not is_called_from_target_send_flow():
                    text = mime_data.text()
                    current_mime = self.mimeData()
                    backup = clone_mime_data(current_mime)
                    companion_logger.log(f"[Clipboard Patch] Intercepted prompt mime copy (len={len(text)}). Applying privacy hints and scheduling restore.")
                    schedule_clipboard_restore(text, backup)
                    
                    private_mime = create_private_mime_data(text)
                    for fmt in mime_data.formats():
                        # Preserve rich formats (incl. text/html) so a paste
                        # inside the privacy window keeps its formatting.
                        if fmt not in ["text/plain", "x-kde-passwordManagerHint", "ExcludeClipboardContentFromMonitorProcessing"]:
                            private_mime.setData(fmt, mime_data.data(fmt))
                            
                    if mode is None:
                        return original_setMimeData(self, private_mime)
                    return original_setMimeData(self, private_mime, mode)
                else:
                    companion_logger.log(f"[Clipboard Patch] Skipping restore scheduling for target addon's own restore_clipboard mime call.")
                
            if mode is None:
                return original_setMimeData(self, mime_data)
            return original_setMimeData(self, mime_data, mode)
        
        QClipboard.setMimeData = patched_setMimeData
        QClipboard._companion_patched = True
        companion_logger.log("[Clipboard Patch] Successfully installed QClipboard backup/restore hooks with privacy hints.")

    from html.parser import HTMLParser
    import html

    class HTMLToCleanTextParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.result = []
            self.ignore_tags = {"style", "script"}
            self.current_ignore = False
            self.ignore_stack = []

        def handle_starttag(self, tag, attrs):
            if tag in self.ignore_tags:
                self.ignore_stack.append(tag)
                self.current_ignore = True
                return
            if tag in {"br", "hr"}:
                self.result.append("\n")
            elif tag in {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr"}:
                if self.result and self.result[-1] != "\n":
                    self.result.append("\n")

        def handle_endtag(self, tag):
            if self.ignore_stack and tag == self.ignore_stack[-1]:
                self.ignore_stack.pop()
                self.current_ignore = bool(self.ignore_stack)
                return
            if tag in {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr"}:
                if self.result and self.result[-1] != "\n":
                    self.result.append("\n")

        def handle_data(self, data):
            if not self.current_ignore:
                self.result.append(data)

    def clean_html_for_ai(html_text: str) -> str:
        if not html_text:
            return ""
        
        # If it doesn't look like HTML, just return it sanitized of extra whitespace
        if "<" not in html_text or ">" not in html_text:
            return " ".join(html_text.split())

        parser = HTMLToCleanTextParser()
        try:
            parser.feed(html_text)
            txt = "".join(parser.result)
        except Exception:
            import re
            txt = re.sub(r'<[^>]+>', ' ', html_text)
        
        txt = html.unescape(txt)
        lines = []
        for line in txt.splitlines():
            cleaned_line = " ".join(line.split())
            if cleaned_line:
                lines.append(cleaned_line)
        
        result = "\n".join(lines)
        if not result.strip() and html_text.strip():
            import re
            result = re.sub(r'<[^>]+>', ' ', html_text)
            result = " ".join(result.split())
            
        return result

    # Hook ResizableWebView __init__ to set up stacked widget layout
    original_init = dock_web_view_mod.ResizableWebView.__init__
    
    def new_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        
        # Track response state variables
        self.is_responding = False
        self.last_text_length = 0
        self.stable_checks = 0
        self.is_hovered = False
        self._companion_monitor_running = False
        self._companion_monitor_started_at = 0.0
        self._companion_monitor_zero_checks = 0
        self._companion_last_height = 0
        self._companion_last_scroll_ratio = None
        self._companion_last_scroll_ch = 0
        self._companion_last_scroll_range = 0
        # Deep-freeze scroll preservation
        self._deep_frozen_url = None
        self._deep_frozen_scroll = None
        self._deep_restore_pending = False
        self._deep_restore_callbacks = []
        self._scroll_bottom_after_load = False
        # Create static screenshot label overlaying the webview
        self.snapshot_label = QLabel(self)
        self.snapshot_label.setScaledContents(True)
        self.snapshot_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.snapshot_label.setStyleSheet("background-color: #1a1a1a;") # Match Anki dark theme
        self.snapshot_label.hide()
        
        # Sync snapshot label geometry on resize
        original_webview_resize = self.webview.resizeEvent
        def new_webview_resize(event):
            if hasattr(self, "snapshot_label") and self.snapshot_label:
                self.snapshot_label.setGeometry(self.webview.geometry())
            if hasattr(self, "progress_bar") and self.progress_bar:
                # Progress bar always at absolute top, full width
                self.progress_bar.setGeometry(0, 0, self.width(), 2)
            if original_webview_resize:
                original_webview_resize(event)
            else:
                super(self.webview.__class__, self.webview).resizeEvent(event)
        self.webview.resizeEvent = new_webview_resize

        # Navigation UI Components (Created directly without container)
        self.btn_back = QPushButton(" < ")
        self.btn_forward = QPushButton(" > ")
        self.btn_reload = QPushButton(" R ")
        self.btn_home = QPushButton(" H ")
        
        # Search UI Component container
        self.search_control = QWidget()
        self.search_control.setMaximumHeight(26)
        search_layout = QHBoxLayout(self.search_control)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(2)

        self.address_bar = QLineEdit()
        self.address_bar.setPlaceholderText("URL or Search...")
        self.address_bar.setMinimumWidth(100)
        self.address_bar.setMaximumWidth(250)
        self.address_bar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.address_bar.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        # Style to match Anki's dark theme text boxes
        self.address_bar.setStyleSheet("QLineEdit { border: 1px solid #555; border-radius: 4px; padding: 2px 6px; background: #2a2a2a; color: #eee; height: 20px; font-size: 13px; }")

        search_layout.addWidget(self.address_bar)
        
        # Helper to capture snapshot for persistent view
        def capture_persistent_snapshot():
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if not cfg.get("enable_persistent_view", True):
                return
            if hasattr(self, "snapshot_label") and self.snapshot_label:
                try:
                    pixmap = self.webview.grab()
                    if not pixmap.isNull() and pixmap.height() > 10:
                        try:
                            pixmap.setDevicePixelRatio(self.webview.devicePixelRatioF())
                        except Exception:
                            pass
                        self.snapshot_label.setPixmap(pixmap)
                        self.snapshot_label.setGeometry(self.webview.geometry())
                        companion_logger.log("[Lifecycle Patch] Pre-captured snapshot for persistent view.")
                except: pass

        def handle_reload():
            capture_persistent_snapshot()

            def _do_reload():
                # Reload page and clear history to prevent back/forward navigation
                self.webview.reload()
                if self.webview.history():
                    self.webview.history().clear()

            # Preserve the current reading position across the reload instead
            # of resetting to the top (or forcing the bottom).
            reload_preserving_scroll(self, _do_reload)
                
        def handle_home():
            capture_persistent_snapshot()
            if hasattr(self, "home_url") and self.home_url:
                self.webview.load(QUrl(self.home_url))
                if self.webview.history():
                    self.webview.history().clear()
                
        self.btn_back.clicked.connect(lambda: (capture_persistent_snapshot(), self.webview.back()))
        self.btn_forward.clicked.connect(lambda: (capture_persistent_snapshot(), self.webview.forward()))
        self.btn_reload.clicked.connect(handle_reload)
        self.btn_home.clicked.connect(handle_home)
        
        def handle_return_pressed():
            if self.address_bar.hasFocus():
                capture_persistent_snapshot()
                # Clear history when a new URL or search is entered manually
                if self.webview.history():
                    self.webview.history().clear()
                navigate_address(self, self.address_bar.text())
                
        self.address_bar.returnPressed.connect(handle_return_pressed)

        # Anki's custom layouts often swallow clicks and key presses. Force focus and intercept Return/Enter.
        class FocusFilter(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.MouseButtonPress:
                    obj.setFocus()
                elif event.type() == QEvent.Type.ShortcutOverride:
                    if event.key() in [Qt.Key.Key_Return, Qt.Key.Key_Enter]:
                        event.accept()
                        return True
                elif event.type() == QEvent.Type.KeyPress:
                    if event.key() in [Qt.Key.Key_Return, Qt.Key.Key_Enter]:
                        handle_return_pressed()
                        event.accept()
                        return True
                return super().eventFilter(obj, event)
                
        self._focus_filter = FocusFilter(self.address_bar)
        self.address_bar.installEventFilter(self._focus_filter)
        
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setFixedHeight(2)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet("QProgressBar { border: none; background: transparent !important; } QProgressBar::chunk { background-color: #2196F3; }")
        self.progress_bar.hide()
        
        # Hook loading signals
        self.webview.loadProgress.connect(lambda p: update_loading_progress(self, p))
        self.webview.urlChanged.connect(lambda u: self.address_bar.setText(u.toString()))
        
        def on_load_started():
            companion_logger.log("[Lifecycle Patch] webview.loadStarted triggered.")
            if getattr(self, "_companion_deep_unload", False):
                # Our own about:blank navigation for deep-idle reclamation. Leave the
                # frozen snapshot and the progress bar exactly as they are, otherwise
                # the sidebar flashes black while the page is being unloaded.
                companion_logger.log("[Lifecycle Patch] Deep-idle unload loadStarted; ignoring.")
                return
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            
            # Immediately try to kill original loading screen before it draws
            hide_original_loading(self)
            
            # Persistent View: If link click (not button), grab now if possible
            if cfg.get("enable_persistent_view", True) and hasattr(self, "snapshot_label"):
                if not self.snapshot_label.isVisible():
                    capture_persistent_snapshot()
                
                if self.snapshot_label.pixmap() and not self.snapshot_label.pixmap().isNull():
                    self.snapshot_label.show()
                    self.snapshot_label.raise_()
                    companion_logger.log("[Lifecycle Patch] Persistent view snapshot shown.")
                else:
                    # If no snapshot, show black screen to prevent white flash
                    self.snapshot_label.show()
                    self.snapshot_label.raise_()
                    companion_logger.log("[Lifecycle Patch] No snapshot available; showing black screen.")

            if cfg.get("enable_progress_bar", True) and hasattr(self, "progress_bar"):
                self.progress_bar.setValue(0)
                self.progress_bar.show()
                self.progress_bar.raise_()
            
            # Keep killing original loading screen periodically during load
            QTimer.singleShot(100, lambda: hide_original_loading(self))
            QTimer.singleShot(500, lambda: hide_original_loading(self))
            
        self.webview.loadStarted.connect(on_load_started)

        # Try to suppress original loading overlay immediately and periodically
        def hide_original_loading(sidebar):
            try:
                # Targeted: the target add-on's branded loading screen is
                # sidebar.grey_widget (with the patron label inside it).
                # Hide only that, plus any widget *explicitly* named as a
                # loading indicator. The previous heuristic hid any large
                # pixmap QLabel intersecting the webview and zero-sized it
                # permanently -- a false positive could destroy real content
                # for the whole session.
                grey = getattr(sidebar, "grey_widget", None)
                if grey is not None:
                    try:
                        if grey.isVisible():
                            grey.hide()
                            if not hasattr(sidebar, "_logged_loading_hide"):
                                companion_logger.log("[Lifecycle Patch] Hid original loading widget (grey_widget).")
                                sidebar._logged_loading_hide = True
                    except Exception:
                        pass
                    return

                own = {
                    id(getattr(sidebar, attr, None))
                    for attr in ("progress_bar", "snapshot_label", "btn_back", "btn_forward", "btn_reload", "btn_home", "address_bar", "search_control", "webview")
                }
                for child in sidebar.findChildren(QWidget):
                    if id(child) in own:
                        continue
                    oname = (child.objectName() or "").lower()
                    if "loading" in oname or "spinner" in oname:
                        child.hide()
                        if not hasattr(sidebar, "_logged_loading_hide"):
                            companion_logger.log(f"[Lifecycle Patch] Hid loading widget '{oname}'.")
                            sidebar._logged_loading_hide = True
            except Exception as e:
                companion_logger.log(f"[Lifecycle Patch] hide_original_loading failed: {e}")

        hide_original_loading(self)
        QTimer.singleShot(2000, lambda: hide_original_loading(self))
            
        # Hook the initial page load to freeze it after 5 seconds
        def on_initial_load(success):
            companion_logger.log(f"[Lifecycle Patch] CustomWebEnginePage.loadFinished triggered! Success state: {success}")
            if getattr(self, "_companion_deep_unload", False):
                # Consume the flag: this was our about:blank deep-idle unload, not a
                # real page load. Keep the frozen screenshot visible and do NOT
                # re-schedule freeze_sidebar -- that would grab the now-blank page and
                # permanently replace the screenshot with a black frame.
                self._companion_deep_unload = False
                companion_logger.log("[Lifecycle Patch] Deep-idle unload finished; keeping frozen snapshot visible.")
                return
            was_restore = bool(getattr(self, "_deep_restore_pending", False))
            if hasattr(self, "snapshot_label"):
                # Delay hiding to ensure page is actually painted. After a deep
                # freeze restore we also need scroll restoration (including its
                # retries for a slowly-booting SPA) to finish first, otherwise
                # the user briefly sees the top of the page.
                if was_restore:
                    QTimer.singleShot(2600, self.snapshot_label.hide)
                else:
                    QTimer.singleShot(150, self.snapshot_label.hide)
            if not success:
                if was_restore:
                    # Do not leave a stale restore pending for the next load.
                    self._deep_restore_pending = False
                    self._deep_frozen_scroll = None
                    flush_deferred_sends(self)
                    companion_logger.log("[Lifecycle Patch] Deep-freeze restore load failed; pending state cleared.")
                if getattr(self, "_scroll_bottom_after_load", False):
                    self._scroll_bottom_after_load = False
                return
            if success:
                # If this load followed a deep freeze, restore the captured
                # scroll (covering nested chat containers). With no captured
                # state, fall back to the bottom where the latest answer is.
                # Retried because a chat SPA's real scroller may not exist yet
                # at loadFinished+300ms, and gated on the loaded URL so a
                # retry can never scroll an unrelated later navigation.
                had_deferred = bool(getattr(self, "_deep_restore_callbacks", None))
                if was_restore:
                    self._deep_restore_pending = False
                    saved = getattr(self, "_deep_frozen_scroll", None)
                    self._deep_frozen_scroll = None
                    try:
                        loaded_url = self.webview.url().toString()
                    except Exception:
                        loaded_url = None
                    if saved:
                        restore_scroll(self, saved, delay=300, expect_url=loaded_url)
                        if not had_deferred:
                            restore_scroll(self, saved, delay=900, expect_url=loaded_url)
                            restore_scroll(self, saved, delay=1700, expect_url=loaded_url)
                        companion_logger.log("[Lifecycle Patch] Restored scroll position after deep freeze.")
                    else:
                        scroll_to_bottom(self, delay=300)
                        scroll_to_bottom(self, delay=1000)
                        companion_logger.log("[Lifecycle Patch] No saved scroll; scrolling to bottom after deep freeze.")
                # Replay any prompt send that was held until this restore
                # finished, otherwise its JS would have been lost on the
                # about:blank -> real page navigation.
                flush_deferred_sends(self)
                # An explicit reload always resets scroll to the top; return
                # to the bottom so the latest AI answer stays visible.
                if getattr(self, "_scroll_bottom_after_load", False):
                    self._scroll_bottom_after_load = False
                    scroll_to_bottom(self, delay=300)
                    scroll_to_bottom(self, delay=1000)
                    companion_logger.log("[Lifecycle Patch] Scrolled to bottom after reload.")
                if not hasattr(self, "home_url") or not self.home_url:
                    self.home_url = self.webview.url().toString()
                    companion_logger.log(f"[Lifecycle Patch] Captured Home URL: {self.home_url}")
                companion_logger.log("[Lifecycle Patch] Initial load finished. Scheduling freeze in 5 seconds...")
                QTimer.singleShot(5000, lambda: freeze_sidebar(self))
                
        if hasattr(self, "webpage") and self.webpage:
            self.webpage.loadFinished.connect(on_initial_load)
            self.webpage._is_terminator_sidebar = True
            companion_logger.log("[Lifecycle Patch] Connected loadFinished signal for initial load freeze.")

        # Inject Browser Controls and Companion Config button
        def inject_companion_button(attempt=0):
            if hasattr(self, "companion_config_btn"):
                return
            try:
                # Find all buttons to locate settings and mnemonic buttons
                buttons = self.findChildren(QPushButton)
                settings_btn = None
                mnemonic_btn = None
                cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
                
                for btn in buttons:
                    txt = btn.text().lower()
                    tooltip = btn.toolTip().lower()
                    
                    if "⚙" in btn.text() or "settings" in tooltip:
                        settings_btn = btn
                    elif "mnemonic" in txt or "mnemonic" in tooltip:
                        mnemonic_btn = btn
                    
                    # Handle configurable button visibility
                    if "add text to card" in tooltip or "wiki" in tooltip:
                        if not cfg.get("show_wiki_button", True):
                            btn.hide()
                            btn.setEnabled(False)
                            if btn.parentWidget() and btn.parentWidget().layout():
                                btn.parentWidget().layout().removeWidget(btn)
                    
                    if "💖" in txt or "donate" in tooltip or "support" in tooltip:
                        if not cfg.get("show_donate_button", True):
                            btn.hide()
                            btn.setEnabled(False)
                            if btn.parentWidget() and btn.parentWidget().layout():
                                btn.parentWidget().layout().removeWidget(btn)

                # Slow construction may not have produced the buttons yet;
                # retry a few times instead of silently never injecting.
                if settings_btn is None and attempt < 5:
                    QTimer.singleShot(500, lambda: inject_companion_button(attempt + 1))
                    return
                if settings_btn is None:
                    companion_logger.log("[Lifecycle Patch] Settings button not found after retries; nav controls not injected.")

                # 1. Inject Search Control next to Mnemonic button
                if mnemonic_btn:
                    prompt_toolbar = mnemonic_btn.parentWidget()
                    if isinstance(prompt_toolbar, QToolBar):
                        prompt_toolbar.addWidget(self.search_control)
                        self.search_control.show()
                        companion_logger.log("[Lifecycle Patch] Injected Search control into prompt QToolBar.")
                    else:
                        layout = prompt_toolbar.layout() if prompt_toolbar else None
                        if layout:
                            if hasattr(layout, 'addWidget'):
                                layout.addWidget(self.search_control)
                                self.search_control.show()
                                companion_logger.log("[Lifecycle Patch] Injected Search control into prompt layout.")

                # 2. Inject Nav Controls and Companion Config button next to Settings cogwheel
                if settings_btn:
                    parent_toolbar = settings_btn.parentWidget()
                    if isinstance(parent_toolbar, QToolBar):
                        from ..config_ui import show_config_dialog
                        
                        # Style nav buttons exactly like config button
                        for btn in [self.btn_back, self.btn_forward, self.btn_reload, self.btn_home]:
                            btn.setFixedSize((settings_btn.sizeHint() if settings_btn.size().isEmpty() else settings_btn.size()))
                            btn.setCursor(Qt.CursorShape.PointingHandCursor)
                            btn.setStyleSheet("QPushButton { margin: 1px; padding: 1px; font-weight: bold; color: #2196F3; }")
                            btn.setToolTip("Browser Navigation")
                        
                        self.companion_config_btn = QPushButton(" C ")
                        self.companion_config_btn.setToolTip("Terminator Companion Config")
                        self.companion_config_btn.setFixedSize((settings_btn.sizeHint() if settings_btn.size().isEmpty() else settings_btn.size()))
                        self.companion_config_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                        self.companion_config_btn.setStyleSheet("QPushButton { margin: 1px; padding: 1px; font-weight: bold; color: #2196F3; }")
                        
                        # Find action for settings button to insert before it
                        settings_action = None
                        for action in parent_toolbar.actions():
                            if parent_toolbar.widgetForAction(action) == settings_btn:
                                settings_action = action
                                break
                        
                        if settings_action:
                            parent_toolbar.insertWidget(settings_action, self.btn_back)
                            parent_toolbar.insertWidget(settings_action, self.btn_forward)
                            parent_toolbar.insertWidget(settings_action, self.btn_reload)
                            parent_toolbar.insertWidget(settings_action, self.btn_home)
                            parent_toolbar.insertWidget(settings_action, self.companion_config_btn)
                        else:
                            parent_toolbar.addWidget(self.btn_back)
                            parent_toolbar.addWidget(self.btn_forward)
                            parent_toolbar.addWidget(self.btn_reload)
                            parent_toolbar.addWidget(self.btn_home)
                            parent_toolbar.addWidget(self.companion_config_btn)
                            
                        self.companion_config_btn.clicked.connect(lambda: show_config_dialog(mw))
                        companion_logger.log("[Lifecycle Patch] Injected Nav buttons and Config button into QToolBar header.")
                    else:
                        # Fallback simple injection if layout structure is different
                        layout = parent_toolbar.layout() if parent_toolbar else None
                        if layout:
                            from ..config_ui import show_config_dialog
                            
                            for btn in [self.btn_back, self.btn_forward, self.btn_reload, self.btn_home]:
                                btn.setFixedSize((settings_btn.sizeHint() if settings_btn.size().isEmpty() else settings_btn.size()))
                                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                                btn.setStyleSheet("QPushButton { margin: 1px; padding: 1px; font-weight: bold; color: #2196F3; }")
                                btn.setToolTip("Browser Navigation")
                                
                            self.companion_config_btn = QPushButton(" C ")
                            self.companion_config_btn.setToolTip("Terminator Companion Config")
                            self.companion_config_btn.setFixedSize((settings_btn.sizeHint() if settings_btn.size().isEmpty() else settings_btn.size()))
                            self.companion_config_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                            self.companion_config_btn.setStyleSheet("QPushButton { margin: 1px; padding: 1px; font-weight: bold; color: #2196F3; }")
                            
                            if hasattr(layout, 'insertWidget'):
                                idx = layout.indexOf(settings_btn)
                                layout.insertWidget(idx, self.btn_back)
                                layout.insertWidget(idx + 1, self.btn_forward)
                                layout.insertWidget(idx + 2, self.btn_reload)
                                layout.insertWidget(idx + 3, self.btn_home)
                                layout.insertWidget(idx + 4, self.companion_config_btn)
                            elif hasattr(layout, 'addWidget'):
                                layout.addWidget(self.btn_back)
                                layout.addWidget(self.btn_forward)
                                layout.addWidget(self.btn_reload)
                                layout.addWidget(self.btn_home)
                                layout.addWidget(self.companion_config_btn)
                                
                            self.companion_config_btn.clicked.connect(lambda: show_config_dialog(mw))
                            companion_logger.log("[Lifecycle Patch] Injected Nav buttons and Config button via layout fallback.")
            except Exception as ex:                companion_logger.log(f"[Lifecycle Patch] Failed to inject header/browser controls: {ex}")

        # Delay injection slightly to ensure original UI is constructed
        QTimer.singleShot(1000, inject_companion_button)

    dock_web_view_mod.ResizableWebView.__init__ = new_init

    # Hook last_text_toolbar to replace "AI" button with QToolButton icon dropdown
    original_last_text_toolbar = dock_web_view_mod.ResizableWebView.last_text_toolbar
    
    def get_cpp_pointer(widget):
        try:
            import PyQt6.sip as sip
            return sip.unwrapinstance(widget)
        except ImportError:
            pass
        try:
            import PyQt5.sip as sip
            return sip.unwrapinstance(widget)
        except ImportError:
            pass
        try:
            import sip
            return sip.unwrapinstance(widget)
        except ImportError:
            pass
        try:
            import shiboken6
            return shiboken6.getCppPointer(widget)
        except ImportError:
            pass
        try:
            import shiboken2
            return shiboken2.getCppPointer(widget)
        except ImportError:
            pass
        return None

    def update_tab_icon(dock_widget, icon):
        ptr = get_cpp_pointer(dock_widget)
        if not ptr:
            return
        from aqt import mw
        from aqt.qt import QTabBar
        for tabbar in mw.findChildren(QTabBar):
            for index in range(tabbar.count()):
                if tabbar.tabData(index) == ptr:
                    tabbar.setTabIcon(index, icon)
                    return

    def get_ai_icon(ai_type):
        import os
        from aqt.qt import QIcon
        try:
            path_manager = importlib.import_module(f"{target_addon_id}.path_manager")
            addon_dir = os.path.dirname(path_manager.__file__)
            logo_map = {
                path_manager.CHAT_GPT: path_manager.CHAT_GPT_LOGO,
                path_manager.GOOGLE_BARD: path_manager.GOOGLE_BARD_LOGO,
                path_manager.BING_CHAT: path_manager.BING_CHAT_LOGO,
                path_manager.CLAUDE: path_manager.CLAUDE_LOGO,
                path_manager.PERPLEXITY: path_manager.PERPLEXITY_LOGO,
                path_manager.DEEP_SEEK: path_manager.DEEP_SEEK_LOGO,
                path_manager.GROK_AI: path_manager.GROK_LOGO,
                path_manager.DUCK_AI: path_manager.DUCK_AI_LOGO,
                path_manager.GOOGLE_AI_MODE: path_manager.GOOGLE_AI_MODE_LOGO,
            }
            logo_file = logo_map.get(ai_type)
            if logo_file:
                return QIcon(os.path.join(addon_dir, logo_file))
        except Exception as e:
            companion_logger.log(f"[get_ai_icon] Error loading icon for {ai_type}: {e}")
        return QIcon()

    def new_last_text_toolbar(self, layout):
        original_make_button = self.make_button
        
        def custom_make_button(button_name, action_function, toolbar, sound=False, tooltip_text=None):
            if button_name == "AI":
                from aqt.qt import QToolButton, QMenu, QAction
                
                btn = QToolButton()
                btn.setText("AI")
                btn.setToolTip("Quick Change AI")
                btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                btn.setStyleSheet(
                    "QToolButton { margin: 1px; padding: 2px 6px; border: 1px solid #555; border-radius: 4px; background: #2a2a2a; color: #eee; font-weight: bold; }"
                    "QToolButton::menu-indicator { image: none; }"
                )
                btn.setFixedHeight(25)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                
                menu = QMenu(btn)
                
                try:
                    path_manager = importlib.import_module(f"{target_addon_id}.path_manager")
                    themes = [t for t in path_manager.THEMES if t not in path_manager.WITHOUT_THEMES]
                except Exception:
                    themes = ["Chat_GPT", "Google_Bard", "Google_AI_mode", "Bing_Chat", "Claude", "perplexity", "DeepSeek", "Grok_AI", "Duck_AI"]
                
                def make_trigger_func(selected_ai):
                    return lambda *args: on_ai_selected(selected_ai)
                
                for theme in themes:
                    icon = get_ai_icon(theme)
                    label = theme.replace("_", " ")
                    action = QAction(icon, label, menu)
                    action.triggered.connect(make_trigger_func(theme))
                    menu.addAction(action)
                
                btn.setMenu(menu)
                
                def on_ai_selected(selected_ai):
                    current_config = mw.addonManager.getConfig(target_addon_id) or {}
                    active_ai = current_config.get("now_AI_type", "Chat_GPT")
                    
                    if selected_ai == active_ai:
                        companion_logger.log(f"[AI Dropdown] Same AI '{selected_ai}' selected. Performing hard refresh...")
                        if hasattr(self, "webview") and self.webview:
                            def _do_hard_reload(_self=self):
                                try:
                                    from aqt.qt import QWebEnginePage
                                    _self.webview.triggerPageAction(QWebEnginePage.WebAction.ReloadAndBypassCache)
                                except Exception:
                                    _self.webview.reload()
                                if _self.webview.history():
                                    _self.webview.history().clear()

                            # Preserve the reading position across the refresh.
                            reload_preserving_scroll(self, _do_hard_reload)
                    else:
                        companion_logger.log(f"[AI Dropdown] Changing AI to '{selected_ai}'...")
                        current_config["now_AI_type"] = selected_ai
                        mw.addonManager.writeConfig(target_addon_id, current_config)
                        
                        try:
                            path_manager = importlib.import_module(f"{target_addon_id}.path_manager")
                            THEME_CHANGE = path_manager.THEME_CHANGE
                            PYGsound = dock_web_view_mod.PYGsound
                            PYGsound(THEME_CHANGE)
                        except Exception as e:
                            companion_logger.log(f"[AI Dropdown] Failed to play sound: {e}")
                            
                        self.change_AI_type(update=False)
                
                self.ai_dropdown = btn
                toolbar.addWidget(btn)
                
                # Initial window icon setup
                try:
                    current_config = mw.addonManager.getConfig(target_addon_id) or {}
                    now_ai = current_config.get("now_AI_type", "Chat_GPT")
                    icon = get_ai_icon(now_ai)
                    self.setWindowIcon(icon)
                    dock_widget = getattr(dock_web_view_mod, "chatGPTdockWidget", None)
                    if dock_widget:
                        dock_widget.setWindowIcon(icon)
                        update_tab_icon(dock_widget, icon)
                        QTimer.singleShot(1000, lambda: update_tab_icon(dock_widget, icon))
                        QTimer.singleShot(5000, lambda: update_tab_icon(dock_widget, icon))
                except Exception as e:
                    companion_logger.log(f"[Sync Icon] Failed to initialize sidebar icon: {e}")

                companion_logger.log("[AI Dropdown] Successfully replaced 'AI' button with QToolButton text dropdown.")
            else:
                original_make_button(button_name, action_function, toolbar, sound, tooltip_text)
                
        self.make_button = custom_make_button
        try:
            original_last_text_toolbar(self, layout)
        finally:
            if hasattr(self, "__dict__") and "make_button" in self.__dict__:
                del self.make_button

    dock_web_view_mod.ResizableWebView.last_text_toolbar = new_last_text_toolbar

    # Sync dropdown selection with actual active AI type
    original_change_AI_type = dock_web_view_mod.ResizableWebView.change_AI_type
    
    def new_change_AI_type(self, update=True):
        original_change_AI_type(self, update=update)
        try:
            # The captured home URL belongs to the previous provider; refresh
            # it so the H (home) button does not navigate to a stale AI.
            try:
                current_url = self.webview.url().toString()
                if current_url and current_url != "about:blank":
                    self.home_url = current_url
            except Exception:
                pass
            config = mw.addonManager.getConfig(target_addon_id) or {}
            now_ai = config.get("now_AI_type", "Chat_GPT")
            icon = get_ai_icon(now_ai)
            self.setWindowIcon(icon)
            dock_widget = getattr(dock_web_view_mod, "chatGPTdockWidget", None)
            if dock_widget:
                dock_widget.setWindowIcon(icon)
                update_tab_icon(dock_widget, icon)
                QTimer.singleShot(500, lambda: update_tab_icon(dock_widget, icon))
        except Exception as e:
            companion_logger.log(f"[Sync Icon] Failed to update sidebar icon: {e}")
            
    dock_web_view_mod.ResizableWebView.change_AI_type = new_change_AI_type

    def navigate_address(sidebar, text):
        if not text.strip(): return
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
            import urllib.parse
            url_str = custom_url + urllib.parse.quote(text)
        sidebar.webview.load(QUrl(url_str))

    def update_loading_progress(sidebar, progress):
        if not hasattr(sidebar, "progress_bar"): return
        if progress < 100:
            if sidebar.progress_bar.isHidden():
                companion_logger.log(f"[Lifecycle Patch] Progress bar shown at {progress}%")
            sidebar.progress_bar.setValue(progress)
            sidebar.progress_bar.show()
            
            # Layering: Webview < Snapshot < Progress Bar
            if hasattr(sidebar, "snapshot_label") and sidebar.snapshot_label.isVisible():
                sidebar.snapshot_label.raise_()
            sidebar.progress_bar.raise_()
        else:
            companion_logger.log("[Lifecycle Patch] Progress finished (100%). Hiding progress bar.")
            sidebar.progress_bar.hide()

    # Gemini/AI chat UIs scroll inside a nested overflow container, not the
    # document. window.scrollY / window.scrollTo cannot see or move that
    # container, which is why a reloaded page appeared to jump to the top even
    # when the window scroll was "correctly" restored. These helpers cover both.
    JS_SCROLL_BOTTOM = r"""
(function() {
    // Scroll only the main chat pane (largest viewport) to the bottom.
    // Scrolling every pane would destroy the user's place in nav/artifact lists,
    // and getComputedStyle on every node thrashes style on large chat DOMs.
    var best = null;
    var bestH = -1;
    var bestR = -1;
    var els = document.querySelectorAll('*');
    for (var i = 0; i < els.length; i++) {
        var el = els[i];
        var range = el.scrollHeight - el.clientHeight;
        if (!(range > 8)) continue;
        var st = window.getComputedStyle(el);
        if (!/(auto|scroll)/.test(st.overflowY)) continue;
        if (el.clientHeight > bestH || (el.clientHeight === bestH && range > bestR)) {
            best = el; bestH = el.clientHeight; bestR = range;
        }
    }
    if (best) best.scrollTop = best.scrollHeight;
    window.scrollTo(0, document.body ? document.body.scrollHeight : 0);
    return true;
})();
"""

    JS_CAPTURE_SCROLL = r"""
(function() {
    var s = {win: (window.pageYOffset || document.documentElement.scrollTop || 0), els: []};
    var els = document.querySelectorAll('*');
    for (var i = 0; i < els.length; i++) {
        var el = els[i];
        var range = el.scrollHeight - el.clientHeight;
        if (!(range > 8)) continue;
        var st = window.getComputedStyle(el);
        if (/(auto|scroll)/.test(st.overflowY)) {
            s.els.push({i: i, top: el.scrollTop, range: range, ch: el.clientHeight, ratio: el.scrollTop / range});
        }
    }
    return JSON.stringify(s);
})();
"""

    JS_RESTORE_SCROLL = r"""(function(payload) {
    try {
        var s = JSON.parse(payload);
        var restored = false;
        window.scrollTo(0, s.win || 0);
        if (s.win) restored = true;
        var els = document.querySelectorAll('*');
        function isScrollable(el) {
            if (!el || !(el.scrollHeight - el.clientHeight > 8)) return false;
            var st = window.getComputedStyle(el);
            return /(auto|scroll)/.test(st.overflowY);
        }
        for (var j = 0; j < s.els.length; j++) {
            var e = s.els[j];
            if (typeof e.ratio === 'number' && e.ratio > 0) {
                // DOM indices are meaningless after an SPA reload. Match the
                // most similar scrollable element (viewport size + range)
                // and apply the captured *ratio*, so it survives content that
                // has grown or shrunk since capture.
                var best = null;
                var bestScore = Infinity;
                for (var k2 = 0; k2 < els.length; k2++) {
                    var cand = els[k2];
                    if (!isScrollable(cand)) continue;
                    var candRange = cand.scrollHeight - cand.clientHeight;
                    var score = Math.abs(Math.log((candRange + 1) / ((e.range || 0) + 1))) + Math.abs(cand.clientHeight - (e.ch || 0)) / Math.max(1, e.ch || cand.clientHeight);
                    if (score < bestScore) { best = cand; bestScore = score; }
                }
                if (best) {
                    var br = best.scrollHeight - best.clientHeight;
                    best.scrollTop = Math.round(e.ratio * br);
                    restored = true;
                }
            } else if (els[e.i] && e.top > 0) {
                // Legacy payload without ratio information.
                els[e.i].scrollTop = e.top;
                restored = true;
            }
        }
        if (!restored) {
            // Nothing captured matched on reload -> bring latest content into
            // view at the bottom rather than leaving the user at the top.
            var bestMain = null;
            var bestH = -1;
            for (var k = 0; k < els.length; k++) {
                var el = els[k];
                if (isScrollable(el) && el.clientHeight > bestH) { bestMain = el; bestH = el.clientHeight; }
            }
            if (bestMain) { bestMain.scrollTop = bestMain.scrollHeight; restored = true; }
            window.scrollTo(0, document.body ? document.body.scrollHeight : 0);
        }
    } catch (err) {}
})"""

    def reload_preserving_scroll(sidebar, do_reload):
        """Capture scroll, then reload, restoring that position afterwards.

        Reuses the deep-restore machinery: the captured state is restored by
        on_initial_load (with retries). A capture that never returns falls
        back to no saved state (bottom) after 1500ms rather than losing the
        reload entirely.
        """
        page = _sidebar_page(sidebar)
        done = {"v": False}

        def _cb(state):
            if done["v"]:
                return
            done["v"] = True
            try:
                sidebar._deep_frozen_scroll = state if isinstance(state, str) and state else None
                sidebar._deep_restore_pending = True
                sidebar._scroll_bottom_after_load = False
            except Exception:
                pass
            do_reload()

        if page is None:
            _cb(None)
            return
        try:
            page.runJavaScript(JS_CAPTURE_SCROLL, _cb)
        except Exception:
            _cb(None)
        QTimer.singleShot(1500, lambda: _cb(None))

    def scroll_to_bottom(sidebar, delay=0):
        def _do():
            try:
                page = _sidebar_page(sidebar)
                if page is not None:
                    page.runJavaScript(JS_SCROLL_BOTTOM)
            except Exception as e:
                companion_logger.log(f"[Lifecycle Patch] scroll-to-bottom failed: {e}")
        if delay:
            QTimer.singleShot(delay, _do)
        else:
            _do()

    def restore_scroll(sidebar, payload, delay=0, expect_url=None):
        def _do():
            try:
                page = _sidebar_page(sidebar)
                if page is None:
                    return
                if expect_url is not None:
                    try:
                        if page.url().toString() != expect_url:
                            return
                    except Exception:
                        return
                page.runJavaScript(JS_RESTORE_SCROLL + "(" + json.dumps(payload) + ");")
            except Exception as e:
                companion_logger.log(f"[Lifecycle Patch] restore-scroll failed: {e}")
        if delay:
            QTimer.singleShot(delay, _do)
        else:
            _do()

    # Best-effort attachment of card media (images / video / audio / other
    # files found in the card HTML) to the AI composer. Tries a file <input>
    # first, then a synthetic `drop`. Site-specific; fails silently.
    JS_ATTACH_MEDIA = r"""(function(payload) {
    try {
        var p = JSON.parse(payload);
        var files = p.files || [];
        if (!files.length) return;
        var dt = new DataTransfer();
        files.forEach(function(f) {
            var bin = atob(f.data);
            var arr = new Uint8Array(bin.length);
            for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
            dt.items.add(new File([arr], f.name, { type: f.type || 'application/octet-stream' }));
        });
        if (!dt.files.length) return;
        var inputs = document.querySelectorAll('input[type="file"]');
        if (inputs.length) {
            for (var k = 0; k < inputs.length; k++) {
                try {
                    // A retry must not attach the same files twice.
                    if (inputs[k].files && inputs[k].files.length) continue;
                    inputs[k].files = dt.files;
                    inputs[k].dispatchEvent(new Event('change', { bubbles: true }));
                } catch (e) {}
            }
        } else {
            var target = null;
            try { target = p.selector ? document.querySelector(p.selector) : null; } catch (e) {}
            if (!target) target = document.body;
            if (target) target.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
        }
    } catch (err) {}
})"""

    # Send verification/rescue for v4 providers. The target's per-provider
    # selectors go stale (e.g. Google AI Mode's obfuscated textarea class),
    # leaving the prompt pasted nowhere / unsent. These fall back to generic
    # composer/send detection and only act when the prompt demonstrably did
    # not reach the conversation.
    JS_VERIFY_SEND = r"""(function(payload) {
    try {
        var p = JSON.parse(payload);
        function toList(raw) { return raw ? raw.split(',').map(function(s){return s.trim();}).filter(Boolean) : []; }
        function vis(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            var st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
        }
        function findInOrder(list) {
            for (var i = 0; i < list.length; i++) {
                var el = document.querySelector(list[i]);
                if (el && vis(el)) return el;
            }
            return null;
        }
        function norm(s) { return (s || '').replace(/\s+/g, ' ').trim(); }
        var composer = findInOrder(toList(p.selectors));
        if (!composer) composer = findInOrder(['[contenteditable="true"][role="textbox"]', '.ql-editor', 'div[contenteditable="true"]']);
        if (!composer) {
            var tas = Array.prototype.filter.call(document.querySelectorAll('textarea'), function(e) { return vis(e) && !e.disabled; });
            if (tas.length) composer = tas[tas.length - 1];
        }
        var ctext = composer ? norm(composer.innerText || composer.value || '').slice(0, 500) : '';
        var bodyText = norm(document.body ? document.body.innerText : '');
        return JSON.stringify({
            found: !!composer,
            composer: ctext,
            contains: p.start ? bodyText.indexOf(norm(p.start)) !== -1 : false
        });
    } catch (err) {
        return JSON.stringify({found: false, composer: '', contains: false});
    }
})"""

    JS_RESCUE_SEND = r"""(function(payload) {
    try {
        var p = JSON.parse(payload);
        function toList(raw) { return raw ? raw.split(',').map(function(s){return s.trim();}).filter(Boolean) : []; }
        function vis(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            var st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
        }
        function findInOrder(list) {
            for (var i = 0; i < list.length; i++) {
                var el = document.querySelector(list[i]);
                if (el && vis(el)) return el;
            }
            return null;
        }
        function findComposer() {
            var c = findInOrder(toList(p.selectors));
            if (c) return c;
            c = findInOrder(['[contenteditable="true"][role="textbox"]', '.ql-editor', 'div[contenteditable="true"]']);
            if (c) return c;
            var tas = Array.prototype.filter.call(document.querySelectorAll('textarea'), function(e) { return vis(e) && !e.disabled; });
            return tas.length ? tas[tas.length - 1] : null;
        }
        function findSend() {
            var b = findInOrder(toList(p.buttons));
            if (b) return b;
            return findInOrder(['button[data-xid="input-plate-send-button"]', 'button[aria-label*="Send"]', 'button[type="submit"]', '.send-button.submit', 'button.send-button']);
        }
        var el = findComposer();
        if (!el) return;
        el.focus();
        document.execCommand('selectAll');
        document.execCommand('insertText', false, p.text);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        setTimeout(function() {
            var btn = findSend();
            if (btn && !btn.disabled && btn.getAttribute('aria-disabled') !== 'true') btn.click();
        }, 400);
    } catch (err) {}
})"""

    JS_CLICK_SEND = r"""(function(payload) {
    try {
        var p = JSON.parse(payload);
        function toList(raw) { return raw ? raw.split(',').map(function(s){return s.trim();}).filter(Boolean) : []; }
        function vis(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            var st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
        }
        function findInOrder(list) {
            for (var i = 0; i < list.length; i++) {
                var el = document.querySelector(list[i]);
                if (el && vis(el)) return el;
            }
            return null;
        }
        var btn = findInOrder(toList(p.buttons));
        if (!btn) btn = findInOrder(['button[data-xid="input-plate-send-button"]', 'button[aria-label*="Send"]', 'button[type="submit"]', '.send-button.submit', 'button.send-button']);
        if (btn && !btn.disabled && btn.getAttribute('aria-disabled') !== 'true') btn.click();
    } catch (err) {}
})"""

    JS_FOCUS_COMPOSER = r"""(function(payload) {
    try {
        var p = JSON.parse(payload);
        function toList(raw) { return raw ? raw.split(',').map(function(s){return s.trim();}).filter(Boolean) : []; }
        function vis(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            var st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
        }
        function findInOrder(list) {
            for (var i = 0; i < list.length; i++) {
                var el = document.querySelector(list[i]);
                if (el && vis(el)) return el;
            }
            return null;
        }
        var composer = findInOrder(toList(p.selectors));
        if (!composer) composer = findInOrder(['[contenteditable="true"][role="textbox"]', '.ql-editor', 'div[contenteditable="true"]']);
        if (!composer) {
            var tas = Array.prototype.filter.call(document.querySelectorAll('textarea'), function(e) { return vis(e) && !e.disabled; });
            if (tas.length) composer = tas[tas.length - 1];
        }
        if (composer) composer.focus();
    } catch (err) {}
})"""

    def attach_card_media(sidebar, selector=None):
        cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
        if not cfg.get("enable_card_media", False):
            return
        files = getattr(sidebar, "_companion_card_media", None)
        if not files:
            return
        try:
            page = _sidebar_page(sidebar)
            if page is None:
                return
            payload = {"files": files, "selector": selector or ""}
            page.runJavaScript(JS_ATTACH_MEDIA + "(" + json.dumps(payload) + ");")
            companion_logger.log(f"[Lifecycle Patch] Attached {len(files)} card media file(s) to AI composer.")
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] card-media attach failed: {e}")

    def flush_deferred_sends(sidebar):
        """Replay sends that were held while a deep-frozen page was restored."""
        try:
            callbacks = getattr(sidebar, "_deep_restore_callbacks", None)
            if not callbacks:
                return 0
            sidebar._deep_restore_callbacks = []
        except RuntimeError:
            # Sidebar widget was destroyed while a restore was pending.
            return 0
        for cb in callbacks:
            try:
                cb()
            except Exception as e:
                companion_logger.log(f"[Lifecycle Patch] Deferred send failed: {e}")
        return len(callbacks)

    def _schedule_deferred_send_check(sidebar, attempt=0):
        def _check():
            try:
                callbacks = getattr(sidebar, "_deep_restore_callbacks", None)
            except RuntimeError:
                return
            if not callbacks:
                return
            pending = bool(getattr(sidebar, "_deep_restore_pending", False))
            page = _sidebar_page(sidebar)
            url_ok = False
            try:
                if page is not None:
                    current = page.url()
                    url_ok = current.isValid() and current.toString() not in ("about:blank", "")
            except Exception:
                url_ok = False
            # A restore of a real chat page routinely takes far longer than
            # 1.5s. Flushing onto about:blank would silently lose the send,
            # so keep waiting while the restore is still pending and only
            # give up after roughly 13s.
            if attempt < 8 and (pending or not url_ok):
                _schedule_deferred_send_check(sidebar, attempt + 1)
                return
            if pending:
                try:
                    sidebar._deep_restore_pending = False
                except Exception:
                    pass
                companion_logger.log("[Lifecycle Patch] Deferred send safety flush after restore timeout.")
            flush_deferred_sends(sidebar)

        QTimer.singleShot(1500, _check)

    def defer_send_until_restored(sidebar, replay):
        """Hold a prompt send until after a pending deep-freeze restore.

        While deep-frozen the page is at about:blank. Running the target's
        send JS immediately after thaw means it executes on the page that is
        navigating away and is silently lost -- the text stays pasted and the
        user has to click send by hand. `replay` is a zero-argument callable
        that performs the whole send (thaw + monitor + original call); only
        the latest queued send is kept, since a newer card supersedes it.
        """
        if not getattr(sidebar, "_deep_frozen_url", None) and not getattr(sidebar, "_deep_restore_pending", False):
            return False
        restore_deep_frozen_page(sidebar)
        try:
            sidebar._deep_restore_callbacks = [replay]
        except RuntimeError:
            return False
        _schedule_deferred_send_check(sidebar)
        companion_logger.log("[Lifecycle Patch] Deferred prompt send until page restore completes.")
        return True

    # Deep-idle helpers.
    # QWebEnginePage.LifecycleState.Frozen only suspends the page so it can resume
    # quickly -- it does NOT release the renderer heap. A long chat session keeps
    # its DOM/JS heap alive, which is why the renderer can sit on ~1 GiB while the
    # sidebar looks "frozen". After a longer idle we additionally drop the page to
    # about:blank so Chromium can free that memory, and restore the URL on thaw.
    DEEP_FREEZE_KEY = "deep_freeze_seconds"

    def _deep_freeze_seconds():
        try:
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            return max(0, int(cfg.get(DEEP_FREEZE_KEY, 0)))
        except Exception:
            return 0

    def _sidebar_page(sidebar):
        page = getattr(sidebar, "webpage", None)
        if page is None:
            try:
                page = sidebar.webview.page()
            except Exception:
                page = None
        return page

    def cancel_deep_freeze(sidebar):
        timer = getattr(sidebar, "_deep_freeze_timer", None)
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception:
                pass
            sidebar._deep_freeze_timer = None

    def deep_freeze(sidebar):
        """Unload the page after a long idle so the renderer frees its heap."""
        try:
            if getattr(sidebar, "is_hovered", False) or getattr(sidebar, "is_responding", False):
                return
            page = _sidebar_page(sidebar)
            if page is None:
                return
            url = page.url()
            if not url.isValid() or url.toString() in ("about:blank", ""):
                return

            # Capture the scroll position before unloading, so the restored
            # page can be scrolled back to where the user left it instead of
            # jumping to the top (which hid the latest response behind a
            # reloaded page).
            def do_unload(scroll_state):
                # The user may have come back while the async scroll capture
                # was in flight. Never unload a page they are looking at.
                if getattr(sidebar, "is_hovered", False) or getattr(sidebar, "is_responding", False):
                    companion_logger.log("[Lifecycle Patch] Deep idle aborted: sidebar became active during scroll capture.")
                    return
                try:
                    # Keep the full JSON scroll state (window + nested chat
                    # containers). An empty result means the capture failed, so
                    # restore will fall back to scrolling to the bottom.
                    sidebar._deep_frozen_scroll = (
                        scroll_state if isinstance(scroll_state, str) and scroll_state else None
                    )
                    sidebar._deep_restore_pending = True
                    # Flag the navigation first: the sidebar's own loadStarted/
                    # loadFinished handlers hide the snapshot and re-schedule a
                    # freeze, which would expose the blank page and then
                    # overwrite the screenshot with black.
                    sidebar._companion_deep_unload = True
                    page.setUrl(QUrl("about:blank"))
                    sidebar._deep_frozen_url = url
                    companion_logger.log(
                        f"[Lifecycle Patch] Deep idle: cleared page ({url.toString()}) to free renderer memory."
                    )
                except Exception as e:
                    companion_logger.log(f"[Lifecycle Patch] Deep freeze unload failed: {e}")

            # The page is frozen by now, so briefly reactivate it to read the
            # scroll position; fall back to 0 (top) if the eval never returns.
            try:
                page.setLifecycleState(dock_web_view_mod.QWebEnginePage.LifecycleState.Active)
            except Exception:
                pass
            _done = {"v": False}

            def _cb(val):
                if _done["v"]:
                    return
                _done["v"] = True
                do_unload(val)

            try:
                page.runJavaScript(JS_CAPTURE_SCROLL, _cb)
            except Exception:
                _cb(None)
            QTimer.singleShot(2000, lambda: _cb(None))
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] Deep freeze failed: {e}")

    def schedule_deep_freeze(sidebar):
        cancel_deep_freeze(sidebar)
        seconds = _deep_freeze_seconds()
        if seconds <= 0:
            return
        try:
            timer = QTimer(sidebar)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: deep_freeze(sidebar))
            timer.start(seconds * 1000)
            sidebar._deep_freeze_timer = timer
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] Could not schedule deep freeze: {e}")

    def restore_deep_frozen_page(sidebar):
        url = getattr(sidebar, "_deep_frozen_url", None)
        if url is None:
            return
        page = _sidebar_page(sidebar)
        if page is None:
            # Keep _deep_frozen_url so a later thaw can still restore.
            return
        sidebar._deep_frozen_url = None
        try:
            # Clear any stale suppression flag first: if the about:blank load never
            # reported loadFinished (page already blank, navigation cancelled, ...),
            # leaving it set would make the NEXT real page load get ignored.
            sidebar._companion_deep_unload = False
            # Remember that the upcoming loadFinished should restore the scroll
            # position captured before the deep freeze.
            sidebar._deep_restore_pending = True
            page.setUrl(url)
            companion_logger.log(f"[Lifecycle Patch] Restored page after deep freeze: {url.toString()}")
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] Could not restore deep frozen page: {e}")

    # Helper functions to freeze and thaw using QStackedWidget
    def freeze_sidebar(sidebar):
        try:
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if not cfg.get("enable_lifecycle_freezing", True):
                return
            
            if sidebar.snapshot_label.isVisible():
                return
                
            if getattr(sidebar, "loading", False) or not sidebar.webview.isVisible():
                return

            if sidebar.is_responding:
                return
                
            if getattr(sidebar, "is_hovered", False):
                return
                
            def capture_and_freeze():
                try:
                    if getattr(sidebar, "is_hovered", False) or sidebar.is_responding or not sidebar.webview.isVisible():
                        return
                        
                    pixmap = sidebar.webview.grab()
                    if pixmap.isNull():
                        return

                    try:
                        pixmap.setDevicePixelRatio(sidebar.webview.devicePixelRatioF())
                    except Exception:
                        pass
                    sidebar.snapshot_label.setPixmap(pixmap)
                    sidebar.snapshot_label.setGeometry(sidebar.webview.geometry())
                    sidebar.snapshot_label.show()
                    sidebar.snapshot_label.raise_()
                    
                    if hasattr(sidebar, "webpage") and sidebar.webpage:
                        try:
                            sidebar.webpage.setLifecycleState(dock_web_view_mod.QWebEnginePage.LifecycleState.Frozen)
                        except Exception:
                            pass
                    if hasattr(sidebar, "stop_timer") and sidebar.stop_timer:
                        try:
                            sidebar.stop_timer.stop()
                        except Exception:
                            pass
                    # Arm the deep-idle page clear for this freeze.
                    schedule_deep_freeze(sidebar)
                except Exception as e:
                    companion_logger.log(f"[Lifecycle Patch] freeze capture failed: {e}")

            QTimer.singleShot(100, capture_and_freeze)
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] freeze_sidebar failed: {e}")

    def thaw_sidebar(sidebar):
        try:
            # Waking up: drop any pending deep-idle page clear.
            cancel_deep_freeze(sidebar)
            if not sidebar.snapshot_label.isVisible():
                return
                
            if hasattr(sidebar, "webpage") and sidebar.webpage:
                try:
                    sidebar.webpage.setLifecycleState(dock_web_view_mod.QWebEnginePage.LifecycleState.Active)
                except Exception:
                    pass
            
            # If the deep-idle path dropped the page, bring it back before unhiding.
            restore_deep_frozen_page(sidebar)

            def complete_thaw():
                try:
                    if not getattr(sidebar, "is_hovered", False) and not sidebar.is_responding:
                        return
                    # During a deep-freeze restore the page is still loading;
                    # keep the frozen snapshot up until loadFinished has had
                    # a chance to restore scroll, otherwise the user sees the
                    # reloaded page jump in at the top.
                    if getattr(sidebar, "_deep_restore_pending", False) or getattr(sidebar, "_deep_frozen_url", None):
                        return
                    sidebar.snapshot_label.hide()
                except Exception as e:
                    companion_logger.log(f"[Lifecycle Patch] thaw completion failed: {e}")

            QTimer.singleShot(80, complete_thaw)
        except Exception as e:
            companion_logger.log(f"[Lifecycle Patch] thaw_sidebar failed: {e}")

    # Hook ResizableWebView hover events
    original_enterEvent = dock_web_view_mod.ResizableWebView.enterEvent
    original_leaveEvent = dock_web_view_mod.ResizableWebView.leaveEvent

    def new_enterEvent(self, event):
        self.is_hovered = True
        thaw_sidebar(self)
        if original_enterEvent:
            original_enterEvent(self, event)
        else:
            super(dock_web_view_mod.ResizableWebView, self).enterEvent(event)

    def new_leaveEvent(self, event):
        self.is_hovered = False
        freeze_sidebar(self)
        if original_leaveEvent:
            original_leaveEvent(self, event)
        else:
            super(dock_web_view_mod.ResizableWebView, self).leaveEvent(event)

    dock_web_view_mod.ResizableWebView.enterEvent = new_enterEvent
    dock_web_view_mod.ResizableWebView.leaveEvent = new_leaveEvent

    # Response progress monitor to auto-detect when Gemini finishes responding
    def stop_response_monitoring(sidebar):
        sidebar._companion_monitor_running = False

    def start_response_monitoring(sidebar):
        sidebar.is_responding = True
        # Every prompt submission runs JS containing "replaceValue"/"execCommand",
        # so without this guard each one started another 2s poll chain on the same
        # sidebar. The chains shared `stable_checks`, so they all woke up every 2s
        # and issued their own round-trip to the renderer for as long as the
        # response stayed unstable. One chain per sidebar is enough.
        if getattr(sidebar, "_companion_monitor_running", False):
            sidebar.stable_checks = 0
            sidebar._companion_monitor_zero_checks = 0
            sidebar._companion_monitor_started_at = time.monotonic()
            sidebar._companion_last_scroll_ratio = None
            return
        sidebar._companion_monitor_running = True
        sidebar._companion_monitor_started_at = time.monotonic()
        sidebar._companion_monitor_zero_checks = 0
        sidebar.last_text_length = 0
        sidebar.stable_checks = 0
        sidebar._companion_last_height = 0
        sidebar._companion_last_scroll_ratio = None
        sidebar._companion_last_scroll_ch = 0
        sidebar._companion_last_scroll_range = 0

        def finish_monitor(reason):
            sidebar.is_responding = False
            stop_response_monitoring(sidebar)
            if reason == "stable":
                # Do not touch scroll while the user is reading -- no bottom
                # pinning, no "correction" of a position they chose. Only if
                # the page was actually refreshed/reset to the very top
                # after generation (current ratio ~0 while their last known
                # reading position was well below the top) do we put them
                # back where they were, by ratio.
                captured_ratio = getattr(sidebar, "_companion_last_scroll_ratio", None)
                captured_payload = None
                if captured_ratio is not None and captured_ratio > 0.1:
                    captured_payload = json.dumps({
                        "win": 0,
                        "els": [{
                            "ratio": captured_ratio,
                            "range": getattr(sidebar, "_companion_last_scroll_range", 0),
                            "ch": getattr(sidebar, "_companion_last_scroll_ch", 0),
                            "top": 0,
                            "i": 0,
                        }],
                    })

                _RATIO_JS = "(function(){var best=null;var bh=-1;var els=document.querySelectorAll('*');for(var i=0;i<els.length;i++){var e=els[i];var r=e.scrollHeight-e.clientHeight;if(!(r>8))continue;var st=window.getComputedStyle(e);if(/(auto|scroll)/.test(st.overflowY)&&e.clientHeight>bh){bh=e.clientHeight;best=e;}}if(!best)return -1;var br=best.scrollHeight-best.clientHeight;return br>0?best.scrollTop/br:0;})();"

                def _check_reset(attempt=0):
                    if captured_payload is None:
                        return
                    page = _sidebar_page(sidebar)
                    if page is None:
                        return

                    def _got(current):
                        try:
                            current_ratio = float(current)
                        except Exception:
                            current_ratio = None
                        if current_ratio is not None and current_ratio < 0.02:
                            restore_scroll(sidebar, captured_payload)
                            companion_logger.log(f"[Lifecycle Patch] Page reset to top after generation; restored last reading position (ratio {captured_ratio:.2f}).")
                        elif attempt < 1:
                            QTimer.singleShot(700, lambda: _check_reset(attempt + 1))

                    try:
                        page.runJavaScript(_RATIO_JS, _got)
                    except Exception:
                        if attempt < 1:
                            QTimer.singleShot(700, lambda: _check_reset(attempt + 1))

                if captured_payload is not None:
                    QTimer.singleShot(400, lambda: _check_reset(0))
                QTimer.singleShot(1700, lambda: freeze_sidebar(sidebar))
            else:
                companion_logger.log(f"[Lifecycle Patch] Response monitor ended ({reason}); unblocking freeze.")
                freeze_sidebar(sidebar)

        def check_response_progress():
            if not sidebar.is_responding:
                stop_response_monitoring(sidebar)
                return

            def on_length_retrieved(length):
                try:
                    if not sidebar.is_responding:
                        stop_response_monitoring(sidebar)
                        return
                    # Poll returns "<innerText length>:<scrollHeight>:<clientHeight>:<ratio>".
                    # Height stability matters: text can stop changing while
                    # KaTeX/images are still reflowing the layout. The ratio
                    # is where the user is actually reading (1.0 = bottom).
                    val = 0
                    height = 0
                    client_h = 0
                    ratio = None
                    try:
                        parts = str(length).split(":")
                        val = int(parts[0])
                        height = int(parts[1]) if len(parts) > 1 else 0
                        client_h = int(parts[2]) if len(parts) > 2 else 0
                        ratio = float(parts[3]) if len(parts) > 3 else None
                    except Exception:
                        try:
                            val = int(length) if length is not None else 0
                        except Exception:
                            val = 0
                    if ratio is not None and val > 0:
                        # Remember the last real reading position; a sudden
                        # drop to ~0 is treated as a page reset, not as the
                        # user choosing the top, so it must not overwrite
                        # the position we would restore to.
                        prev_ratio = getattr(sidebar, "_companion_last_scroll_ratio", None)
                        if ratio >= 0.02 or prev_ratio is None or prev_ratio < 0.1:
                            sidebar._companion_last_scroll_ratio = ratio
                            sidebar._companion_last_scroll_ch = client_h
                            sidebar._companion_last_scroll_range = max(0, height - client_h)

                    started = getattr(sidebar, "_companion_monitor_started_at", 0.0)
                    if started and time.monotonic() - started > 600:
                        finish_monitor("timeout")
                        return

                    if val == 0:
                        # Blank/login/error page: never declare "stable", but
                        # do not poll (and block freezing) forever either.
                        sidebar._companion_monitor_zero_checks = getattr(sidebar, "_companion_monitor_zero_checks", 0) + 1
                        if sidebar._companion_monitor_zero_checks >= 5:
                            finish_monitor("blank page")
                            return
                        QTimer.singleShot(2000, check_response_progress)
                        return
                    sidebar._companion_monitor_zero_checks = 0

                    if val == sidebar.last_text_length and height == getattr(sidebar, "_companion_last_height", 0):
                        sidebar.stable_checks += 1
                    else:
                        sidebar.stable_checks = 0
                        sidebar.last_text_length = val
                        sidebar._companion_last_height = height
                    if sidebar.stable_checks >= 3:
                        finish_monitor("stable")
                    else:
                        QTimer.singleShot(2000, check_response_progress)
                except Exception:
                    sidebar.is_responding = False
                    stop_response_monitoring(sidebar)
                    freeze_sidebar(sidebar)

            try:
                sidebar.webview.page().runJavaScript(
                    "(function(){var len=document.body?document.body.innerText.length:0;var best=null;var bh=-1;var els=document.querySelectorAll('*');for(var i=0;i<els.length;i++){var e=els[i];var r=e.scrollHeight-e.clientHeight;if(!(r>8))continue;var st=window.getComputedStyle(e);if(/(auto|scroll)/.test(st.overflowY)&&e.clientHeight>bh){bh=e.clientHeight;best=e;}}var h=best?best.scrollHeight:0;var br=best?(best.scrollHeight-best.clientHeight):0;var ratio=(best&&br>0)?best.scrollTop/br:0;return len+':'+h+':'+bh+':'+ratio;})();",
                    on_length_retrieved,
                )
            except Exception:
                sidebar.is_responding = False
                stop_response_monitoring(sidebar)
                freeze_sidebar(sidebar)

        QTimer.singleShot(4000, check_response_progress)

    def find_sidebar_from_page(page):
        try:
            if hasattr(page, "view") and callable(page.view):
                v = page.view()
                if v and hasattr(v, "parent_window") and v.parent_window:
                    return v.parent_window
            if hasattr(page, "parent") and callable(page.parent):
                p = page.parent()
                if p:
                    if hasattr(p, "parent_window") and p.parent_window:
                        return p.parent_window
                    elif hasattr(p, "page") and p.page() == page:
                        if hasattr(p, "parent_window") and p.parent_window:
                            return p.parent_window
            for widget in mw.findChildren(dock_web_view_mod.ResizableWebView):
                if hasattr(widget, "webview") and widget.webview and widget.webview.page() == page:
                    return widget
        except Exception:
            pass
        return None

    # Hook QWebEnginePage.runJavaScript
    original_runJavaScript = dock_web_view_mod.QWebEnginePage.runJavaScript

    def patched_runJavaScript(self, *args, **kwargs):
        if not getattr(self, "_is_terminator_sidebar", False):
            return original_runJavaScript(self, *args, **kwargs)

        js_code = args[0] if args else ""
        if "document.body.innerText.length" in js_code:
            return original_runJavaScript(self, *args, **kwargs)

        try:
            sidebar = find_sidebar_from_page(self)
            if sidebar:
                thaw_sidebar(sidebar)
                # Only monitor if it looks like a submit action
                if isinstance(js_code, str) and ("replaceValue" in js_code or "execCommand" in js_code):
                    start_response_monitoring(sidebar)
        except Exception:
            pass
            
        return original_runJavaScript(self, *args, **kwargs)

    dock_web_view_mod.QWebEnginePage.runJavaScript = patched_runJavaScript

    # Hook ResizableWebView.auto_click_v2
    if hasattr(dock_web_view_mod.ResizableWebView, "auto_click_v2"):
        original_auto_click_v2 = dock_web_view_mod.ResizableWebView.auto_click_v2
        
        def new_auto_click_v2(self, *args, **kwargs):
            def run_send():
                self.is_responding = True
                # Check if frozen BEFORE thawing
                was_frozen = hasattr(self, "snapshot_label") and self.snapshot_label.isVisible()

                thaw_sidebar(self)
                start_response_monitoring(self)

                if was_frozen:
                    # If we were frozen, we must delay the JS execution to give Chromium
                    # enough time to fully resume the lifecycle state from 'Frozen' to 'Active'.
                    # Otherwise, the runJavaScript call might be silently ignored.
                    QTimer.singleShot(200, lambda: original_auto_click_v2(self, *args, **kwargs))
                else:
                    return original_auto_click_v2(self, *args, **kwargs)

            if defer_send_until_restored(self, run_send):
                return
            return run_send()
            
        dock_web_view_mod.ResizableWebView.auto_click_v2 = new_auto_click_v2

    # auto_click_v4 drives Gemini/Google AI, Bing and Perplexity. It has the
    # same deep-freeze race: its paste + send JS is silently lost if the page
    # is still at about:blank when the target schedules it.
    if hasattr(dock_web_view_mod.ResizableWebView, "auto_click_v4"):
        original_auto_click_v4 = dock_web_view_mod.ResizableWebView.auto_click_v4

        def new_auto_click_v4(self, *args, **kwargs):
            selector = args[1] if len(args) > 1 else None
            prompt_text = args[2] if len(args) > 2 else ""
            button_selector = args[3] if len(args) > 3 else None

            def _verify_and_rescue():
                if not prompt_text:
                    return
                page = _sidebar_page(self)
                if page is None:
                    return
                start_norm = " ".join(str(prompt_text).split())[:80]
                payload = json.dumps({"selectors": selector or "", "buttons": button_selector or "", "start": start_norm})

                def _got(result):
                    try:
                        data = json.loads(result) if isinstance(result, str) else {}
                    except Exception:
                        return
                    if data.get("contains"):
                        return
                    composer_text = data.get("composer") or ""
                    if data.get("found") and start_norm and start_norm in composer_text:
                        companion_logger.log("[Lifecycle Patch] Prompt pasted but not sent; clicking send button.")
                        page.runJavaScript(JS_CLICK_SEND + "(" + json.dumps(payload) + ");")
                    elif data.get("found"):
                        companion_logger.log("[Lifecycle Patch] Prompt paste lost (composer not focused/found by target selectors); rescuing with generic composer detection.")
                        rescue_payload = json.dumps({"selectors": selector or "", "buttons": button_selector or "", "text": prompt_text})
                        page.runJavaScript(JS_RESCUE_SEND + "(" + json.dumps(rescue_payload) + ");")
                    else:
                        companion_logger.log("[Lifecycle Patch] Could not locate AI composer to verify send.")

                try:
                    page.runJavaScript(JS_VERIFY_SEND + "(" + json.dumps(payload) + ");", _got)
                except Exception as e:
                    companion_logger.log(f"[Lifecycle Patch] Send verification failed: {e}")

            def run_send():
                # v4 pastes via the clipboard and contains neither
                # "replaceValue" nor "execCommand", so the runJavaScript hook
                # never starts the response monitor for Gemini/Bing/etc.
                # Without this, is_responding stays False: the snapshot is
                # never hidden after a frozen auto-send, the page can be
                # frozen mid-stream, and the generation-finish handling
                # below never runs for the provider that needs it most.
                was_frozen = hasattr(self, "snapshot_label") and self.snapshot_label.isVisible()
                self.is_responding = True
                try:
                    self.webview.setFocus()
                except Exception:
                    pass
                thaw_sidebar(self)
                start_response_monitoring(self)

                def _invoke():
                    # Pre-focus the real composer (generic fallbacks included)
                    # so the target's clipboard paste lands in the right place
                    # even when its provider selector is stale.
                    try:
                        _page = _sidebar_page(self)
                        if _page is not None:
                            _page.runJavaScript(JS_FOCUS_COMPOSER + "(" + json.dumps(json.dumps({"selectors": selector or ""})) + ");")
                    except Exception:
                        pass
                    result = original_auto_click_v4(self, *args, **kwargs)
                    # Two attempts: the composer/file input may not exist yet at
                    # 350ms; the JS guard prevents double-attachment on retry.
                    QTimer.singleShot(350, lambda: attach_card_media(self, selector))
                    QTimer.singleShot(1200, lambda: attach_card_media(self, selector))
                    # If the target's stale selectors missed the composer,
                    # the paste/send above silently did nothing. Verify after
                    # the target's own submit delay has passed and rescue.
                    QTimer.singleShot(2500, _verify_and_rescue)
                    return result

                if was_frozen:
                    # Give Chromium time to resume from Frozen before the
                    # target's focus/paste timers start (mirrors v2 wrapper).
                    QTimer.singleShot(400, _invoke)
                    return None
                return _invoke()

            if defer_send_until_restored(self, run_send):
                return
            return run_send()

        dock_web_view_mod.ResizableWebView.auto_click_v4 = new_auto_click_v4

    # (Removed: a handle_audio_state patch that targeted ResizableWebView.
    # The target defines that method on CustomWebEnginePage, so the patch
    # never installed; its body also assumed sidebar attributes a page
    # object does not have. Dead code with a latent trap -- deleted.)

    # Hook ResizableWebView.set_last_text
    if hasattr(dock_web_view_mod.ResizableWebView, "set_last_text"):
        original_set_last_text = dock_web_view_mod.ResizableWebView.set_last_text
        def patched_set_last_text(self, text):
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if cfg.get("enable_card_media", False) and isinstance(text, str):
                # Extract local media BEFORE stripping HTML for the AI prompt,
                # so the files can be attached separately by the send patch.
                self._companion_card_media = extract_card_media(text)
            else:
                self._companion_card_media = []
            if cfg.get("enable_html_cleanup", True) and isinstance(text, str):
                text = clean_html_for_ai(text)
            return original_set_last_text(self, text)
        dock_web_view_mod.ResizableWebView.set_last_text = patched_set_last_text

    # Hook ResizableWebView.get_field_text
    if hasattr(dock_web_view_mod.ResizableWebView, "get_field_text"):
        original_get_field_text = dock_web_view_mod.ResizableWebView.get_field_text

        def patched_get_field_text(self, card=None):
            config = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            original_config = mw.addonManager.getConfig(target_addon_id) or {}
            requested_card = card

            if card is None and mw.state == "review":
                card = mw.reviewer.card

            # "send_multiple_fields" is a target-behaviour key (its own config
            # popup writes it there); fall back to the companion copy only when
            # the target store has no value, so the two dialogs cannot desync.
            multiple_fields = original_config.get(
                "send_multiple_fields", config.get("send_multiple_fields", False)
            )
            if card and multiple_fields:
                self.last_card = card
                note = card.note()
                self.last_card_note = note
                note_type = note.note_type()

                if hasattr(self, "is_excluded_note_type") and self.is_excluded_note_type(original_config, note_type):
                    return

                parts = []
                for field_name, field_value in note.items():
                    if clean_html_for_ai(field_value).strip():
                        parts.append(f"<b>{field_name}</b>:<br>{field_value}")
                text = "<br><br>".join(parts) if parts else ""
                self.set_last_text(text)
                return

            # Preserve the target's "card=None means current review card"
            # semantics. Passing the resolved card here hits the target's
            # `else: return` and leaves the previous card's text as last_text,
            # so prompt buttons would send stale card data.
            return original_get_field_text(self, requested_card)

        dock_web_view_mod.ResizableWebView.get_field_text = patched_get_field_text

    # Hook the configuration UI SetPopupConfig
    try:
        config_mod = importlib.import_module(f"{target_addon_id}.config.PopUpAnkiConfig")
        original_config_init = config_mod.SetPopupConfig.__init__
        def new_config_init(self, *args, **kwargs):
            original_config_init(self, *args, **kwargs)
            try:
                tab_widget = self.findChild(QTabWidget)
                if tab_widget:
                    for i in range(tab_widget.count()):
                        if tab_widget.tabText(i) == self.TAB_SEVEN:
                            fields_tab_widget = tab_widget.widget(i)
                            layout = fields_tab_widget.layout()
                            if layout:
                                cfg = mw.addonManager.getConfig(target_addon_id) or {}
                                comp_cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
                                
                                self.send_multiple_fields_checkbox = QCheckBox("Send Multiple Fields")
                                self.send_multiple_fields_checkbox.setChecked(cfg.get("send_multiple_fields", False))
                                layout.insertWidget(layout.count() - 1, self.send_multiple_fields_checkbox)

                                self.add_to_new_card_checkbox = QCheckBox("Enable 'Add to New Card'")
                                self.add_to_new_card_checkbox.setChecked(comp_cfg.get("enable_add_to_new_card", True))
                                layout.insertWidget(layout.count() - 1, self.add_to_new_card_checkbox)
                                break
            except: pass
        config_mod.SetPopupConfig.__init__ = new_config_init

        original_save_config = config_mod.SetPopupConfig.save_config_fontfamiles
        def new_save_config(self):
            original_save_config(self)
            try:
                if hasattr(self, "send_multiple_fields_checkbox"):
                    val = self.send_multiple_fields_checkbox.isChecked()
                    cfg = mw.addonManager.getConfig(target_addon_id) or {}
                    cfg["send_multiple_fields"] = val
                    mw.addonManager.writeConfig(target_addon_id, cfg)
                
                if hasattr(self, "add_to_new_card_checkbox"):
                    val = self.add_to_new_card_checkbox.isChecked()
                    comp_cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
                    comp_cfg["enable_add_to_new_card"] = val
                    mw.addonManager.writeConfig(__name__.split(".")[0], comp_cfg)
            except: pass
        config_mod.SetPopupConfig.save_config_fontfamiles = new_save_config
    except: pass

    dock_web_view_mod._companion_lifecycle_patched = True
