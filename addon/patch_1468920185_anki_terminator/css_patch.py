from aqt import mw
from aqt.qt import *
from ..logger import companion_logger

def inject_gemini_performance_css(page: QWebEnginePage):
    if page is None:
        return
    performance_js = """
(function() {
    const root = document.head || document.documentElement;
    if (!root) return;
    if (document.getElementById('anki-performance-optimizer')) return;
    const style = document.createElement('style');
    style.id = 'anki-performance-optimizer';
    style.textContent = `
        *, *::before, *::after {
            animation-delay: 0s !important;
            animation-duration: 0s !important;
            transition-delay: 0s !important;
            transition-duration: 0s !important;
            backdrop-filter: none !important;
        }
    `;
    root.appendChild(style);
})();
"""
    page.runJavaScript(performance_js)
    companion_logger.log("CSS patch injected successfully (Gemini animations/transitions disabled)")

def patch(dock_web_view_mod):
    target_addon_id = dock_web_view_mod.__name__.split('.')[0]
    if getattr(dock_web_view_mod, "_companion_css_patched", False):
        companion_logger.log(f"[CSS Patch] Already applied for {target_addon_id}; skipping.")
        return
    original_inject = dock_web_view_mod.ResizableWebView.inject_javascript

    def patched_inject(self):
        # Call original ChatGPT check
        original_inject(self)
        
        # Check if CSS optimization is enabled dynamically
        config = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
        if not config.get("enable_css_optimization", True):
            return

        # Companion optimization for Gemini-family providers. Google_Bard is
        # the original name; the currently active Gemini entry is
        # Google_AI_mode, which the previous literal check missed entirely.
        addon_config = mw.addonManager.getConfig(target_addon_id)
        if addon_config and addon_config.get("now_AI_type") in ("Google_Bard", "Google_AI_mode"):
            page = getattr(self, "webpage", None)
            if page is not None:
                inject_gemini_performance_css(page)

    dock_web_view_mod.ResizableWebView.inject_javascript = patched_inject
    dock_web_view_mod._companion_css_patched = True
    companion_logger.log(f"Successfully hooked ResizableWebView.inject_javascript for CSS injection (target: {target_addon_id}).")
