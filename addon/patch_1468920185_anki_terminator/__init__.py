# addon/patch_1468920185_anki_terminator/__init__.py
import importlib
import os
from ..logger import companion_logger

_AI_HINTS_CFG_CACHE = {"value": None}
_AI_HINTS_REFRESH_REGISTERED = False
_CONFIG_UPDATED_CALLBACKS = []
_CONFIG_UPDATED_HOOKED = False


def _cfg_bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("false", "0", "no", "off", ""):
            return False
        if lowered in ("true", "1", "yes", "on"):
            return True
    return bool(value)


def register_config_updated_callback(callback):
    """Fan-out wrapper around mw.addonManager.setConfigUpdatedAction.

    Anki stores only a single callback per add-on package, so multiple
    companion patch modules calling setConfigUpdatedAction directly would
    overwrite each other. Registering here ensures every subscriber runs.
    """
    global _CONFIG_UPDATED_HOOKED
    if callback not in _CONFIG_UPDATED_CALLBACKS:
        _CONFIG_UPDATED_CALLBACKS.append(callback)
    if _CONFIG_UPDATED_HOOKED:
        return
    try:
        from aqt import mw
        if hasattr(mw.addonManager, "setConfigUpdatedAction"):
            pkg = __name__.split(".")[0]

            def _dispatch(*args, **kwargs):
                for cb in list(_CONFIG_UPDATED_CALLBACKS):
                    try:
                        cb(*args, **kwargs)
                    except Exception as e:
                        companion_logger.log(f"[Terminator Companion] Config update callback error: {e}")

            mw.addonManager.setConfigUpdatedAction(pkg, _dispatch)
            _CONFIG_UPDATED_HOOKED = True
    except Exception:
        pass


def _ai_hints_optimization_enabled():
    if _AI_HINTS_CFG_CACHE["value"] is None:
        try:
            from aqt import mw
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            _AI_HINTS_CFG_CACHE["value"] = _cfg_bool(cfg.get("enable_ai_hints_optimization", True), True)
        except Exception:
            _AI_HINTS_CFG_CACHE["value"] = True
    return _AI_HINTS_CFG_CACHE["value"]


def _register_ai_hints_config_refresh():
    global _AI_HINTS_REFRESH_REGISTERED
    if _AI_HINTS_REFRESH_REGISTERED:
        return
    _AI_HINTS_REFRESH_REGISTERED = True

    def _refresh(*_args, **_kwargs):
        _AI_HINTS_CFG_CACHE["value"] = None

    register_config_updated_callback(_refresh)


def apply_ai_hints_patch():
    # The installed AI-Hints clean_ai_hints_from_text now has a superior
    # implementation (balanced div stripping, string-aware JSON decoding,
    # whole-cloze skipping, case-insensitive fast path). The companion's
    # former fork of it was stale and less correct, so it is gone: this
    # wrapper only honours the enable toggle (with a cached config, since
    # getConfig re-reads two files from disk on every call and this runs for
    # every browser cell) and otherwise delegates to upstream unchanged.
    try:
        import sys
        found = False
        patched = False
        for name, module in list(sys.modules.items()):
            if not name.endswith("anki_terminator_patch"):
                continue
            if not hasattr(module, "clean_ai_hints_from_text"):
                continue
            found = True
            if hasattr(module, "_companion_optimized"):
                continue
            original_clean = module.clean_ai_hints_from_text

            def optimized_clean_ai_hints_from_text(text, _orig=original_clean):
                if not isinstance(text, str):
                    return _orig(text)
                if _ai_hints_optimization_enabled():
                    lowered = text.lower()
                    if "hints" not in lowered and "options" not in lowered:
                        return text.strip()
                return _orig(text)

            module.clean_ai_hints_from_text = optimized_clean_ai_hints_from_text
            module._companion_optimized = True
            patched = True
            companion_logger.log("[AI-Hints Patch] Wrapped clean_ai_hints_from_text (delegates to upstream implementation).")
        _register_ai_hints_config_refresh()
        if not found:
            companion_logger.log("[AI-Hints Patch] Module 'anki_terminator_patch' not found in sys.modules yet.")
        elif not patched:
            companion_logger.log("[AI-Hints Patch] clean_ai_hints_from_text already wrapped.")
    except Exception as e:
        companion_logger.log(f"[AI-Hints Patch] Patch failed: {e}")


def apply_patches():
    # Install the easylist mock BEFORE importing anything from the target:
    # merely importing dock_web_view pulls in ad_blocker, whose class body
    # parses easylist.txt. Mocking only around the later ad_blocker import
    # (as before) never fired because the module was already cached, so the
    # file was parsed once uselessly at import and again on first request.
    import builtins as _builtins
    import io as _io
    _original_open = _builtins.open

    def _custom_open(file, *args, **kwargs):
        try:
            path_str = os.fspath(file) if isinstance(file, (str, os.PathLike)) else None
        except Exception:
            path_str = None
        if isinstance(path_str, str) and os.path.basename(path_str).lower() == "easylist.txt":
            return _io.StringIO("")
        return _original_open(file, *args, **kwargs)

    _builtins.open = _custom_open
    active_targets = []
    try:
        for addon_id in ["1468920185", "1448033349"]:
            try:
                importlib.import_module(f"{addon_id}.dock_web_view")
                active_targets.append(addon_id)
            except ImportError:
                continue
            except Exception as e:
                companion_logger.log(f"[Terminator Companion] Detection import for {addon_id} failed: {e}")
                continue
    finally:
        _builtins.open = _original_open

    if not active_targets:
        companion_logger.log("[Terminator Companion] No active Anki Terminator addons found to patch.")
        return

    for target_id in active_targets:
        companion_logger.log(f"[Terminator Companion] Found target addon {target_id}. Applying patches...")
        
        # 1. Apply AdBlocker patches (easylist parse is deferred to first
        # request by the mock installed during detection above)
        try:
            ad_blocker_mod = importlib.import_module(f"{target_id}.ad_blocker")

            from . import ad_blocker_patch
            ad_blocker_patch.patch(ad_blocker_mod)
        except Exception as e:
            companion_logger.log(f"[Terminator Companion] [{target_id}] AdBlocker patch failed: {e}")

        # 2. Apply WebEngine, Lifecycle, and Context Menu patches
        try:
            dock_web_view_mod = importlib.import_module(f"{target_id}.dock_web_view")
            add_fields_mod = importlib.import_module(f"{target_id}.context_menu.add_fields")
            from . import css_patch
            from . import lifecycle_patch
            from . import context_menu_patch
            from . import popup_nav_patch
            css_patch.patch(dock_web_view_mod)
            lifecycle_patch.patch(dock_web_view_mod)
            context_menu_patch.patch(add_fields_mod, dock_web_view_mod)
            popup_nav_patch.patch(dock_web_view_mod)
            
            # Register close_all_dock_widget to shutdown/profile close hooks to delete WebEnginePage properly
            if hasattr(dock_web_view_mod, "close_all_dock_widget"):
                from aqt import gui_hooks
                # Anki 26.x renamed/removed `gui_hooks.exiting`; register on whichever
                # shutdown hooks this Anki version actually exposes.
                registered = []
                close_fn = dock_web_view_mod.close_all_dock_widget
                for hook_name in ("profile_will_close", "exiting"):
                    hook = getattr(gui_hooks, hook_name, None)
                    if hook is None or not hasattr(hook, "append"):
                        continue
                    # Avoid double-registration on re-import (26.x hooks are
                    # not plain lists; check the backing _hooks list).
                    hook_list = getattr(hook, "_hooks", hook)
                    try:
                        already = close_fn in hook_list
                    except Exception:
                        already = False
                    if already:
                        registered.append(hook_name)
                        continue
                    hook.append(close_fn)
                    registered.append(hook_name)
                companion_logger.log(
                    f"[Terminator Companion] [{target_id}] Registered close_all_dock_widget "
                    f"to {'/'.join(registered) if registered else 'no'} hooks."
                )
        except Exception as e:
            companion_logger.log(f"[Terminator Companion] [{target_id}] Webview/Lifecycle/Context Menu patch failed: {e}")

        # 3. Defer startup WebEngineView initialization to prevent thread block at startup
        try:
            add_menu_mod = importlib.import_module(f"{target_id}.add_menu")
            if hasattr(add_menu_mod, "setup_chatGPTwidget"):
                from aqt import gui_hooks
                original_setup = add_menu_mod.setup_chatGPTwidget

                # Bind loop variables now: with two active targets the plain
                # closure would late-bind to the *last* target's setup.
                def deferred_setup_chatGPTwidget(_tid=target_id, _setup=original_setup):
                    companion_logger.log(f"[Terminator Companion] [{_tid}] Executing deferred setup_chatGPTwidget...")
                    from aqt.qt import QTimer
                    QTimer.singleShot(1000, _setup)

                # Anki 26.x gui_hooks are custom `_aqt.hooks.*` objects, not plain lists,
                # so `in` / iteration raise TypeError. Fall back to the backing `_hooks`
                # list when present; older Anki exposes the list directly.
                init_hook = getattr(gui_hooks, "main_window_did_init", None)
                if init_hook is None or not hasattr(init_hook, "append"):
                    companion_logger.log(f"[Terminator Companion] [{target_id}] main_window_did_init hook unavailable; leaving registration untouched.")
                else:
                    hook_list = getattr(init_hook, "_hooks", init_hook)
                    if original_setup in hook_list:
                        init_hook.remove(original_setup)
                        init_hook.append(deferred_setup_chatGPTwidget)
                        companion_logger.log(f"[Terminator Companion] [{target_id}] Successfully deferred setup_chatGPTwidget on main_window_did_init.")
                    else:
                        companion_logger.log(f"[Terminator Companion] [{target_id}] setup_chatGPTwidget not found on main_window_did_init; leaving registration untouched.")
        except Exception as e:
            companion_logger.log(f"[Terminator Companion] [{target_id}] Deferring startup initialization failed: {e}")

    # 4. Apply AI-Hints optimization patch
    apply_ai_hints_patch()
    try:
        from aqt.qt import QTimer
        QTimer.singleShot(2000, apply_ai_hints_patch)
    except Exception:
        pass

# Apply immediately on module import
apply_patches()
