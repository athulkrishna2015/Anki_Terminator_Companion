# addon/config_ui_general_tab.py
from aqt.qt import *
from aqt import mw


def _cfg_bool(config, key, default=True):
    value = config.get(key, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)

class GeneralTab(QWidget):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.setup_ui()
        
    def setup_ui(self):
        layout = QVBoxLayout(self)
        
        # Optimization Toggles
        self.group = QGroupBox("Active Optimizations")
        group_layout = QVBoxLayout(self.group)
        
        self.lifecycle_chk = QCheckBox("Enable Smart CPU Freezing (Lifecycle State)")
        self.lifecycle_chk.setChecked(_cfg_bool(self.config, "enable_lifecycle_freezing", True))
        self.lifecycle_chk.setToolTip("Puts Gemini to sleep (Frozen state) 5 seconds after loading, and wakes it temporarily during prompts.")
        
        self.adblocker_chk = QCheckBox("Enable Ad-Blocker O(1) Suffix Match Optimization")
        self.adblocker_chk.setChecked(_cfg_bool(self.config, "enable_adblocker_optimization", True))
        self.adblocker_chk.setToolTip("Optimizes adblock rule parsing using O(1) set-lookup domain suffixes instead of O(N) linear loops.")
        
        self.css_chk = QCheckBox("Inject CSS Gemini Animation Disabler")
        self.css_chk.setChecked(_cfg_bool(self.config, "enable_css_optimization", True))
        self.css_chk.setToolTip("Injects custom styles into Gemini to completely disable background animations and glowing gradients.")
        
        self.html_cleanup_chk = QCheckBox("Enable HTML Stripping for AI Prompts")
        self.html_cleanup_chk.setChecked(_cfg_bool(self.config, "enable_html_cleanup", True))
        self.html_cleanup_chk.setToolTip("Automatically strips HTML formatting from card fields before sending prompts to the AI (preserves LaTeX).")

        self.card_media_chk = QCheckBox("Attach Card Media to AI")
        self.card_media_chk.setChecked(_cfg_bool(self.config, "enable_card_media", False))
        self.card_media_chk.setToolTip("Best-effort: also attach images / video / audio / files embedded in the card to the AI composer (only works on AI sites that accept file uploads; needs restart of Anki). Off by default.")

        self.explain_cloze_chk = QCheckBox("Explain Cloze (Sidebar Right-Click)")
        self.explain_cloze_chk.setChecked(_cfg_bool(self.config, "enable_explain_cloze", True))
        self.explain_cloze_chk.setToolTip("Adds 'Explain cloze with AnkiTerminator' to the sidebar right-click menu, censoring cloze answers before sending.")

        self.ai_hints_opt_chk = QCheckBox("Enable AI-Hints O(n) Regex Bypass Optimization")
        self.ai_hints_opt_chk.setChecked(_cfg_bool(self.config, "enable_ai_hints_optimization", True))
        self.ai_hints_opt_chk.setToolTip("Speeds up card rendering by short-circuiting expensive AI-Hints clean regex scans when no hints are present.")

        self.right_click_hints_chk = QCheckBox("Enable AI-Hints Context Menu Preservation")
        self.right_click_hints_chk.setChecked(_cfg_bool(self.config, "enable_right_click_hints_preservation", True))
        self.right_click_hints_chk.setToolTip("Ensures AI-Hints JSON data block at the end of card fields is not overwritten during right-click context menu inserts.")

        self.add_to_new_card_chk = QCheckBox("Enable 'Add to New Card' (Context Menu & Toolbar)")
        self.add_to_new_card_chk.setChecked(_cfg_bool(self.config, "enable_add_to_new_card", True))
        self.add_to_new_card_chk.setToolTip("Adds a shortcut to create a new Anki card from the sidebar selection via right-click.")

        self.progress_bar_chk = QCheckBox("Enable Sleek Progress Bar")
        self.progress_bar_chk.setChecked(_cfg_bool(self.config, "enable_progress_bar", True))
        self.progress_bar_chk.setToolTip("Shows a thin blue progress bar at the top of the sidebar while pages are loading.")

        self.persistent_view_chk = QCheckBox("Enable Persistent View (Flicker-Free Transitions)")
        self.persistent_view_chk.setChecked(_cfg_bool(self.config, "enable_persistent_view", True))
        self.persistent_view_chk.setToolTip("Keeps the current page visible until the new one is fully loaded, preventing white/blank screens during navigation.")

        self.clipboard_clear_chk = QCheckBox("Automatically Clear Clipboard after AI Paste")
        self.clipboard_clear_chk.setChecked(_cfg_bool(self.config, "enable_clipboard_clearing", True))
        self.clipboard_clear_chk.setToolTip("Automatically clears the system clipboard 1.5 seconds after a prompt is sent to prevent clipboard pollution.")

        # Toolbar Settings
        self.toolbar_group = QGroupBox("Toolbar Settings")
        toolbar_layout = QVBoxLayout(self.toolbar_group)

        self.show_wiki_chk = QCheckBox("Show 'Wiki' (?) Button")
        self.show_wiki_chk.setChecked(_cfg_bool(self.config, "show_wiki_button", True))
        
        self.show_donate_chk = QCheckBox("Show 'Donate' (💖) Button")
        self.show_donate_chk.setChecked(_cfg_bool(self.config, "show_donate_button", True))

        toolbar_layout.addWidget(self.show_wiki_chk)
        toolbar_layout.addWidget(self.show_donate_chk)

        # Search Engine Configuration
        self.search_group = QGroupBox("Search & Address Bar Settings")
        search_layout = QFormLayout(self.search_group)

        self.search_engine_combo = QComboBox()
        self.search_engine_combo.addItems(["Google", "DuckDuckGo", "Bing", "Custom"])
        stored_engine = str(self.config.get("search_engine", "Google") or "Google")
        self.search_engine_combo.setCurrentText(stored_engine)
        if self.search_engine_combo.currentIndex() == -1:
            # Hand-edited/legacy value not in the list: fall back instead of
            # persisting an empty engine on save.
            self.search_engine_combo.setCurrentText("Google")

        self.custom_search_edit = QLineEdit()
        self.custom_search_edit.setText(str(self.config.get("custom_search_url", "https://www.google.com/search?q=") or "https://www.google.com/search?q="))
        self.custom_search_edit.setPlaceholderText("e.g., https://example.com/search?q=")
        self.custom_search_edit.setEnabled(self.search_engine_combo.currentText() == "Custom")
        self._custom_url_text = self.custom_search_edit.text()
        self._last_search_engine = self.search_engine_combo.currentText()
        
        self.search_engine_combo.currentTextChanged.connect(self._on_search_engine_changed)

        search_layout.addRow("Search Engine:", self.search_engine_combo)
        search_layout.addRow("Search URL / Template:", self.custom_search_edit)

        # Multiple Fields Toggle
        self.send_multiple_chk = QCheckBox("Send Multiple Fields to AI")
        send_multiple_val = None
        try:
            installed_addons = mw.addonManager.allAddons() or []
        except Exception:
            installed_addons = []
        for target_id in ["1468920185", "1448033349"]:
            if target_id in installed_addons:
                try:
                    cfg = mw.addonManager.getConfig(target_id) or {}
                    if "send_multiple_fields" in cfg:
                        send_multiple_val = _cfg_bool(cfg, "send_multiple_fields", False)
                        if send_multiple_val:
                            break
                except Exception:
                    continue
        if send_multiple_val is None:
            send_multiple_val = _cfg_bool(self.config, "send_multiple_fields", False)
        self.send_multiple_chk.setChecked(send_multiple_val)
        self.send_multiple_chk.setToolTip("Concatenates all non-empty fields of the current card and sends them to the AI instead of just the priority field.")

        group_layout.addWidget(self.lifecycle_chk)
        group_layout.addWidget(self.adblocker_chk)
        group_layout.addWidget(self.css_chk)
        group_layout.addWidget(self.html_cleanup_chk)
        group_layout.addWidget(self.card_media_chk)
        group_layout.addWidget(self.explain_cloze_chk)
        group_layout.addWidget(self.ai_hints_opt_chk)
        group_layout.addWidget(self.right_click_hints_chk)
        group_layout.addWidget(self.add_to_new_card_chk)
        group_layout.addWidget(self.progress_bar_chk)
        group_layout.addWidget(self.persistent_view_chk)
        group_layout.addWidget(self.clipboard_clear_chk)
        group_layout.addWidget(self.send_multiple_chk)
        
        layout.addWidget(self.group)
        layout.addWidget(self.toolbar_group)
        layout.addWidget(self.search_group)
        
        # Deep-idle duration form (nothing else to configure here)
        form_layout = QFormLayout()
        self.deep_freeze_sb = QSpinBox(self)
        self.deep_freeze_sb.setRange(0, 3600)
        self.deep_freeze_sb.setSingleStep(60)
        self.deep_freeze_sb.setSuffix(" seconds")
        try:
            self.deep_freeze_sb.setValue(int(self.config.get("deep_freeze_seconds", 0)))
        except (TypeError, ValueError):
            self.deep_freeze_sb.setValue(0)
        self.deep_freeze_sb.setToolTip(
            "After the sidebar has been frozen this long, unload the page entirely so Chromium "
            "can release the renderer's memory. Thawing reloads the page. Set to 0 to disable. "
            "Default 0 (off) because system-level OOM protections (oomd, memory caps) are now standard."
        )
        form_layout.addRow("Deep Idle Memory Free:", self.deep_freeze_sb)
        
        layout.addLayout(form_layout)
        layout.addStretch()

    def _on_search_engine_changed(self, text):
        # Remember the user's custom URL when leaving Custom so peeking at a
        # preset engine does not destroy it.
        if getattr(self, "_last_search_engine", None) == "Custom":
            self._custom_url_text = self.custom_search_edit.text()
        self._last_search_engine = text
        self.custom_search_edit.setEnabled(text == "Custom")
        if text == "Custom":
            self.custom_search_edit.setText(getattr(self, "_custom_url_text", ""))
        elif text == "Google":
            self.custom_search_edit.setText("https://www.google.com/search?q=")
        elif text == "DuckDuckGo":
            self.custom_search_edit.setText("https://duckduckgo.com/?q=")
        elif text == "Bing":
            self.custom_search_edit.setText("https://www.bing.com/search?q=")

    def get_settings(self):
        return {
            "enable_lifecycle_freezing": self.lifecycle_chk.isChecked(),
            "enable_adblocker_optimization": self.adblocker_chk.isChecked(),
            "enable_css_optimization": self.css_chk.isChecked(),
            "enable_html_cleanup": self.html_cleanup_chk.isChecked(),
            "enable_card_media": self.card_media_chk.isChecked(),
            "enable_explain_cloze": self.explain_cloze_chk.isChecked(),
            "enable_ai_hints_optimization": self.ai_hints_opt_chk.isChecked(),
            "enable_right_click_hints_preservation": self.right_click_hints_chk.isChecked(),
            "enable_add_to_new_card": self.add_to_new_card_chk.isChecked(),
            "enable_progress_bar": self.progress_bar_chk.isChecked(),
            "enable_persistent_view": self.persistent_view_chk.isChecked(),
            "enable_clipboard_clearing": self.clipboard_clear_chk.isChecked(),
            "show_wiki_button": self.show_wiki_chk.isChecked(),
            "show_donate_button": self.show_donate_chk.isChecked(),
            "search_engine": self.search_engine_combo.currentText(),
            "custom_search_url": self.custom_search_edit.text().strip(),
            "deep_freeze_seconds": self.deep_freeze_sb.value(),
            "send_multiple_fields": self.send_multiple_chk.isChecked()
        }
