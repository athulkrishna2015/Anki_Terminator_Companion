import fnmatch
import threading
from urllib.parse import urlparse
from aqt import mw
from aqt.qt import *
from ..logger import companion_logger


def get_url_domains(url):
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return []
        hostname = hostname.lower().rstrip(".")
        parts = hostname.split(".")
        return [".".join(parts[i:]) for i in range(len(parts))]
    except Exception:
        return []


def _norm_host(host):
    host = (host or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host.rstrip(".")


def _normalize_rule(raw):
    """Normalize an EasyList host/path rule or an extra-list entry.

    Hosts are lowercased (request hosts are), IPv6 brackets are stripped to
    match urlparse().hostname, and full-URL extras become host[/path].
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        host = _norm_host(parsed.hostname or "")
        path = (parsed.path or "").lstrip("/")
        return host + ("/" + path if path else "")
    if "/" in raw:
        host, rest = raw.split("/", 1)
        return _norm_host(host) + "/" + rest
    return _norm_host(raw)


def _classify(rule, pure, path_rules, wildcard_rules):
    if not rule:
        return
    if "*" in rule and "/" not in rule:
        wildcard_rules.append(rule)
    elif "/" in rule:
        path_rules.append(rule)
    else:
        pure.add(rule)


def _path_rule_matches(rule, parsed, suffixes):
    if "/" not in rule:
        return False
    host_pat, path_pat = rule.split("/", 1)
    req_path = parsed.path or ""
    if parsed.query:
        req_path += "?" + parsed.query
    if host_pat:
        if "*" in host_pat:
            if not any(fnmatch.fnmatchcase(suf, host_pat) for suf in suffixes):
                return False
        elif host_pat not in suffixes:
            return False
    wanted = "/" + path_pat
    if "*" in wanted:
        return fnmatch.fnmatchcase(req_path, wanted) or fnmatch.fnmatchcase(req_path, wanted + "*")
    return req_path.startswith(wanted) or ("/" + path_pat) in req_path


def match_rules(url, pure_domains_set, path_rules_list, wildcard_rules=None):
    suffixes = get_url_domains(url)
    for dom in suffixes:
        if dom in (pure_domains_set or ()):
            return True
    if wildcard_rules:
        hostname = suffixes[0] if suffixes else ""
        for pat in wildcard_rules:
            if hostname and fnmatch.fnmatchcase(hostname, pat):
                return True
            if any(fnmatch.fnmatchcase(suf, pat) for suf in suffixes):
                return True
    if path_rules_list:
        try:
            parsed = urlparse(url)
        except Exception:
            return False
        for rule in path_rules_list:
            if _path_rule_matches(rule, parsed, suffixes):
                return True
    return False


def patch(ad_blocker_mod):
    AdBlockerClass = ad_blocker_mod.AdBlocker
    if getattr(AdBlockerClass, "_companion_patched", False):
        companion_logger.log("[AdBlocker Patch] Already applied; skipping.")
        return
    original_intercept_request = AdBlockerClass.interceptRequest

    # getConfig() re-reads config.json + meta.json from disk on every call;
    # interceptRequest runs per network request. Cache the toggle and
    # invalidate it when Anki reports a config update for this add-on.
    _enabled_cache = {"value": None}

    def _adblock_enabled():
        if _enabled_cache["value"] is None:
            try:
                cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
                _enabled_cache["value"] = bool(cfg.get("enable_adblocker_optimization", True))
            except Exception:
                _enabled_cache["value"] = True
        return _enabled_cache["value"]

    try:
        if hasattr(mw.addonManager, "setConfigUpdatedAction"):
            def _refresh(*_args):
                _enabled_cache["value"] = None
            mw.addonManager.setConfigUpdatedAction(__name__.split(".")[0], _refresh)
    except Exception:
        pass

    # 1. Redefine load_ad_domains_from_easylist
    def optimized_load_ad_domains(path=ad_blocker_mod.easylist_path):
        companion_logger.log("[AdBlocker Patch] Optimizing ad-blocker rule matching loading...")
        block_pure, block_path, block_wild = set(), [], []
        allow_pure, allow_path, allow_wild = set(), [], []
        extra_allow_pure, extra_allow_path, extra_allow_wild = set(), [], []

        with open(path, encoding="utf8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("!"):
                    continue
                if line.startswith("@@||"):
                    domain = _normalize_rule(line[4:].split("$")[0].split("^")[0])
                    _classify(domain, allow_pure, allow_path, allow_wild)
                elif line.startswith("||"):
                    domain = _normalize_rule(line[2:].split("$")[0].split("^")[0])
                    _classify(domain, block_pure, block_path, block_wild)

        for domain in getattr(ad_blocker_mod, "extra_block_domain_list", []) or []:
            _classify(_normalize_rule(domain), block_pure, block_path, block_wild)
        for domain in getattr(ad_blocker_mod, "extra_allow_domain_list", []) or []:
            _classify(_normalize_rule(domain), extra_allow_pure, extra_allow_path, extra_allow_wild)

        companion_logger.log(
            f"[AdBlocker Patch] Optimization complete: {len(block_pure)} pure block domains, "
            f"{len(block_path)} path rules, {len(block_wild)} wildcard rules."
        )
        return {
            "block_pure": block_pure, "block_path": block_path, "block_wild": block_wild,
            "allow_pure": allow_pure, "allow_path": allow_path, "allow_wild": allow_wild,
            "extra_allow_pure": extra_allow_pure, "extra_allow_path": extra_allow_path,
            "extra_allow_wild": extra_allow_wild,
        }

    ad_blocker_mod.load_ad_domains_from_easylist = optimized_load_ad_domains

    _rules_lock = threading.Lock()
    AdBlockerClass.block_pure_domains = None
    AdBlockerClass.block_path_rules = None
    AdBlockerClass.block_wildcard_rules = []
    AdBlockerClass.allow_pure_domains = None
    AdBlockerClass.allow_path_rules = None
    AdBlockerClass.allow_wildcard_rules = []
    AdBlockerClass.extra_allow_pure_domains = set()
    AdBlockerClass.extra_allow_path_rules = []
    AdBlockerClass.extra_allow_wildcard_rules = []
    AdBlockerClass._companion_rules_ready = False
    AdBlockerClass._companion_rules_failed = False

    def _ensure_rules():
        if AdBlockerClass._companion_rules_ready:
            return True
        if AdBlockerClass._companion_rules_failed:
            return False
        with _rules_lock:
            if AdBlockerClass._companion_rules_ready:
                return True
            if AdBlockerClass._companion_rules_failed:
                return False
            try:
                rules = optimized_load_ad_domains()
            except Exception as e:
                # Cache the failure: retrying the full parse (and logging) on
                # every request would stall the page load indefinitely.
                AdBlockerClass._companion_rules_failed = True
                companion_logger.log(f"[AdBlocker Patch] Rule load failed, falling back to original: {e}")
                return False
            AdBlockerClass.block_pure_domains = rules["block_pure"]
            AdBlockerClass.block_path_rules = rules["block_path"]
            AdBlockerClass.block_wildcard_rules = rules["block_wild"]
            AdBlockerClass.allow_pure_domains = rules["allow_pure"]
            AdBlockerClass.allow_path_rules = rules["allow_path"]
            AdBlockerClass.allow_wildcard_rules = rules["allow_wild"]
            AdBlockerClass.extra_allow_pure_domains = rules["extra_allow_pure"]
            AdBlockerClass.extra_allow_path_rules = rules["extra_allow_path"]
            AdBlockerClass.extra_allow_wildcard_rules = rules["extra_allow_wild"]
            AdBlockerClass._companion_rules_ready = True
            return True

    def optimized_intercept_request(self, info: QWebEngineUrlRequestInfo):
        if not _adblock_enabled():
            return original_intercept_request(self, info)
        if not _ensure_rules():
            return original_intercept_request(self, info)
        try:
            url = info.requestUrl().toString()
            first_party_url = info.firstPartyUrl().toString()

            if any(site in first_party_url for site in (getattr(ad_blocker_mod, "disabled_on_sites", []) or [])):
                return

            # User-configured extra allow entries always win.
            if match_rules(url, self.extra_allow_pure_domains, self.extra_allow_path_rules, self.extra_allow_wildcard_rules):
                return

            engine = getattr(self, "adblock_engine", None)
            if engine:
                # The Rust engine applies @@ exception rules (including
                # $domain/type scoping) natively. Consulting the flattened
                # Python allow list first would over-allow whole hosts, e.g.
                # @@||host^$generichide must not unblock network requests.
                resource_type = ad_blocker_mod.QT_RESOURCE_TYPES.get(info.resourceType(), "other")
                result = engine.check_network_urls(
                    url=url,
                    source_url=first_party_url,
                    request_type=resource_type,
                )
                if result.matched:
                    companion_logger.log(f"[AdBlocker Patch] Blocked ad (Rust Engine): {url}")
                    info.block(True)
            else:
                if match_rules(url, self.allow_pure_domains, self.allow_path_rules, self.allow_wildcard_rules):
                    return
                if match_rules(url, self.block_pure_domains, self.block_path_rules, self.block_wildcard_rules):
                    companion_logger.log(f"[AdBlocker Patch] Blocked ad (Fallback Match): {url}")
                    info.block(True)
        except Exception as e:
            companion_logger.log(f"[AdBlocker Patch] Error in optimized interceptRequest: {e}")

    AdBlockerClass.interceptRequest = optimized_intercept_request
    AdBlockerClass._companion_patched = True
    companion_logger.log("[AdBlocker Patch] Successfully hooked AdBlocker interceptRequest with O(1) matching & diagnostic logs.")
