# addon/config_ui.py
from aqt import mw
from aqt.qt import *
from .config_ui_general_tab import GeneralTab
from .config_ui_logs_tab import LogsTab
from .tab_support import SupportTabMixin
from .logger import companion_logger

class CompanionConfigDialog(QDialog, SupportTabMixin):
    def __init__(self, parent=None):
        super().__init__(parent if parent is not None else mw)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle("Terminator Companion Config")
        self.resize(550, 480)
        self.config = mw.addonManager.getConfig(__name__.split(".")[0]) or {}

        # Main Layout
        self.main_layout = QVBoxLayout(self)

        # Tab Widget
        self.tabs = QTabWidget(self)

        # 1. General Tab
        self.general_tab = GeneralTab(self.config, self)
        self.tabs.addTab(self.general_tab, "General Settings")

        # 2. Logs Tab
        self.logs_tab = LogsTab(self)
        self.tabs.addTab(self.logs_tab, "Performance Logs")

        # 3. Support Tab
        self.support_tab = self._create_support_tab()
        self.tabs.addTab(self.support_tab, "Support")

        self.main_layout.addWidget(self.tabs)

        # Bottom Buttons
        self.bottom_layout = QHBoxLayout()
        self.save_btn = QPushButton("Save Settings", self)
        self.save_btn.clicked.connect(self.save_config)
        self.close_btn = QPushButton("Close", self)
        self.close_btn.clicked.connect(self.close)

        self.bottom_layout.addStretch()
        self.bottom_layout.addWidget(self.save_btn)
        self.bottom_layout.addWidget(self.close_btn)
        self.main_layout.addLayout(self.bottom_layout)

    def save_config(self):
        settings = self.general_tab.get_settings()
        errors = []
        try:
            # Re-read fresh state so keys changed elsewhere while this dialog
            # was open are not reverted by our stale snapshot.
            fresh = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            fresh.update(settings)
            self.config = fresh
            mw.addonManager.writeConfig(__name__.split(".")[0], self.config)
        except Exception as e:
            errors.append(str(e))
            companion_logger.log(f"[Config] Save failed: {e}")

        # Sync to Anki Terminator config
        send_multiple = settings.get("send_multiple_fields", False)
        try:
            installed_addons = mw.addonManager.allAddons() or []
        except Exception:
            installed_addons = []
        for target_id in ["1468920185", "1448033349"]:
            if target_id in installed_addons:
                try:
                    anki_terminator_config = mw.addonManager.getConfig(target_id) or {}
                    anki_terminator_config["send_multiple_fields"] = send_multiple
                    mw.addonManager.writeConfig(target_id, anki_terminator_config)
                except Exception as e:
                    errors.append(str(e))
                    companion_logger.log(f"[Config] Sync to {target_id} failed: {e}")

        if errors:
            QMessageBox.warning(self, "Save incomplete", "Some settings could not be saved:\n" + "\n".join(errors))
        else:
            QMessageBox.information(self, "Success", "Settings saved successfully!\nPlease restart Anki for changes to take effect.")

    def closeEvent(self, event):
        try:
            self.logs_tab.disconnect_logger()
        except Exception:
            pass
        try:
            webview = getattr(self, "support_webview", None)
            if webview is not None and hasattr(webview, "cleanup"):
                webview.cleanup()
        except Exception:
            pass
        for attr in ("_companion_config_dialog", "_companion_support_dialog"):
            try:
                if getattr(mw, attr, None) is self:
                    setattr(mw, attr, None)
            except Exception:
                pass
        event.accept()

def show_config_dialog(parent=None):
    existing = getattr(mw, "_companion_config_dialog", None)
    if existing is not None:
        try:
            if existing.isVisible():
                existing.raise_()
                existing.activateWindow()
                return
        except Exception:
            pass
    dialog = CompanionConfigDialog(parent)
    mw._companion_config_dialog = dialog
    dialog.show()
