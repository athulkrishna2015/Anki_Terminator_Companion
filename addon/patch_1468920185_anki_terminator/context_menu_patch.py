# addon/patch_1468920185_anki_terminator/context_menu_patch.py
import html as _html
import re as _re
import unicodedata as _unicodedata
from ..logger import companion_logger

# Set on the main thread when a field-paste is launched; read by the
# background-thread writer instead of touching mw.addonManager off-thread.
_HINTS_PRESERVATION_ENABLED = True

_MAX_REMOTE_IMAGE_BYTES = 25 * 1024 * 1024

_MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "image/tiff": ".tif",
}


def _ext_for_mime(mime):
    import mimetypes as _mimetypes
    norm = (mime or "").split(";", 1)[0].strip().lower()
    if norm in _MIME_TO_EXT:
        return _MIME_TO_EXT[norm]
    return _mimetypes.guess_extension(norm) or ".png"


def _fallback_plain_to_html(text):
    """Escape plain selected text for insertion as field HTML."""
    if not isinstance(text, str):
        return ""
    return _html.escape(text).replace("\r\n", "\n").replace("\n", "<br>")


def _format_selected_for_field(selected):
    """Turn newlines into <br> outside <pre> blocks only."""
    if not isinstance(selected, str):
        return ""
    parts = _re.split(r'(<pre\b[^>]*>.*?</pre>)', selected, flags=_re.IGNORECASE | _re.DOTALL)
    out = []
    for part in parts:
        if part.lower().startswith("<pre"):
            out.append(part)
        else:
            out.append(part.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>"))
    return "".join(out)


def _is_boundary_word_char(ch):
    """Return True for word characters in spaced scripts (Latin/Cyrillic/Greek/digits),
    excluding Unicode category Lo (CJK/Thai/etc. spaceless scripts)."""
    return bool(ch) and (ch == "_" or (ch.isalnum() and _unicodedata.category(ch) != "Lo"))


def _replace_standalone_text(text, ans, replacement):
    """Replace ans in text only where it stands alone.

    Word-boundary checks apply to spaced scripts (including accented Latin,
    Cyrillic, Greek, etc.), while spaceless scripts (Unicode category Lo,
    such as CJK) allow substring matches so answers in those scripts can
    still be censored. All-caps answers are matched case-sensitively so
    e.g. "US" cannot censor "us". Internal whitespace matches any run.
    """
    if not ans:
        return text
    ans_stripped = ans.strip()
    tokens = [tok for tok in _re.split(r"\s+", ans_stripped) if tok]
    if not tokens:
        return text
    pattern_src = r"\s+".join(_re.escape(tok) for tok in tokens)
    flags = 0 if (len(ans_stripped) > 1 and ans_stripped.isupper()) else _re.IGNORECASE
    pattern = _re.compile(pattern_src, flags)
    result = []
    last_idx = 0
    for match in pattern.finditer(text):
        start, end = match.span()
        if start > 0 and _is_boundary_word_char(text[start - 1]) and _is_boundary_word_char(text[start]):
            result.append(text[last_idx:end])
        elif end < len(text) and _is_boundary_word_char(text[end]) and _is_boundary_word_char(text[end - 1]):
            result.append(text[last_idx:end])
        else:
            result.append(text[last_idx:start])
            result.append(replacement)
        last_idx = end
    result.append(text[last_idx:])
    return "".join(result)


def _normalize_cloze_answer(raw):
    if not isinstance(raw, str):
        return ""
    text = _re.sub(r"<br\s*/?>", " ", raw, flags=_re.IGNORECASE)
    text = _re.sub(r"<[^>]+>", "", text)
    text = _html.unescape(text)
    return _re.sub(r"\s+", " ", text).strip()


_AI_HINTS_OPEN_RE = _re.compile(
    r'<div\b[^>]*class=["\'][^"\']*(?:ai-hints-json|ai-hints-container)["\'][^>]*>',
    flags=_re.IGNORECASE,
)
_AI_HINTS_TOKEN_RE = _re.compile(r"<div\b[^>]*(?<!/)>|</div\s*>", flags=_re.IGNORECASE)
_AI_HINTS_SEP_TAIL_RE = _re.compile(r'(?:[\s\r\n]|<div>\s*</div>|<br\s*/?>|&nbsp;)*\Z', flags=_re.IGNORECASE)
_AI_HINTS_SEP_HEAD_RE = _re.compile(r'(?:[\s\r\n]|<div>\s*</div>|<br\s*/?>|&nbsp;)*', flags=_re.IGNORECASE)


def _extract_ai_hints_blocks(value):
    """Return (base_text, [block_html]) with div-nesting-aware block spans."""
    if not isinstance(value, str) or "ai-hints" not in value.lower():
        return value, []
    blocks = []
    result = ""
    pos = 0
    while True:
        m = _AI_HINTS_OPEN_RE.search(value, pos)
        if m is None:
            result += value[pos:]
            break
        depth = 1
        end = None
        for tm in _AI_HINTS_TOKEN_RE.finditer(value, m.end()):
            if tm.group(0)[1] == "/":
                depth -= 1
                if depth == 0:
                    end = tm.end()
                    break
            else:
                depth += 1
        if end is None:
            result += value[pos:]
            break
        blocks.append(value[m.start():end])
        result = _AI_HINTS_SEP_TAIL_RE.sub("", result + value[pos:m.start()])
        pos = _AI_HINTS_SEP_HEAD_RE.match(value, end).end()
    return result, blocks


def _localize_data_and_blob_images(selected_html):
    """Synchronously import data: images and drop blob: images."""
    if not isinstance(selected_html, str) or "<img" not in selected_html.lower():
        return selected_html
    try:
        from aqt import mw
        import base64 as _b64
        import hashlib as _hashlib
        import urllib.parse as _urlparse
        if getattr(mw, "col", None) is None:
            return selected_html
    except Exception:
        return selected_html

    pattern = _re.compile(r"(<img\b[^>]*\bsrc\s*=\s*)([\"'])(.*?)\2", _re.IGNORECASE)
    out = []
    last = 0
    count = 0
    for match in pattern.finditer(selected_html):
        if count >= 10:
            break
        src = match.group(3)
        src_lower = src.strip().lower()
        new_src = None
        try:
            if src_lower.startswith("data:"):
                header, sep, payload = src.strip().partition(",")
                if not sep:
                    continue
                header_parts = [p.strip() for p in header[5:].split(";")]
                mime = header_parts[0].lower() if header_parts and header_parts[0] else "image/png"
                is_b64 = any(p.lower() == "base64" for p in header_parts[1:])
                if is_b64:
                    data = _b64.b64decode(payload, validate=False)
                else:
                    data = _urlparse.unquote_to_bytes(payload)
                if not data or len(data) > _MAX_REMOTE_IMAGE_BYTES:
                    continue
                ext = _ext_for_mime(mime)
                fname = "pasted-" + _hashlib.sha256(data).hexdigest()[:12] + ext
                new_src = mw.col.media.write_data(fname, data)
            elif src_lower.startswith("blob:"):
                companion_logger.log("[Context Menu] Dropping blob: image (cannot be imported from Python).")
                new_src = ""
        except Exception as e:
            companion_logger.log(f"[Context Menu] Image localization failed ({src[:60]}...): {e}")
            new_src = None
        if new_src is None:
            continue
        out.append(selected_html[last:match.start(3)])
        out.append(new_src)
        last = match.end(3)
        count += 1
    out.append(selected_html[last:])
    return "".join(out)


_IMAGE_FETCH_POOL = None


def _fetch_remote_image(url):
    import urllib.request as _urlrequest
    clean_url = _html.unescape(url)
    req = _urlrequest.Request(clean_url, headers={"User-Agent": "Mozilla/5.0"})
    with _urlrequest.urlopen(req, timeout=4) as resp:
        mime = (resp.headers.get_content_type() or "image/png").lower()
        if not (mime.startswith("image/") or mime == "application/octet-stream"):
            raise ValueError(f"Non-image content type: {mime}")
        data = resp.read(_MAX_REMOTE_IMAGE_BYTES + 1)
        if len(data) > _MAX_REMOTE_IMAGE_BYTES:
            raise ValueError("Remote image exceeds 25 MB limit")
        return mime, data


def _localize_selected_images_async(selected_html, done):
    """Import data:/blob: images now; fetch http(s) images off-thread.

    Remote fetches run in a small thread pool and completion is polled on
    the GUI thread with QTimer, so a slow image server cannot freeze Anki
    during a paste. Unfinished fetches after ~10s keep their remote src.
    """
    html2 = _localize_data_and_blob_images(selected_html)
    if not isinstance(html2, str) or "<img" not in html2.lower():
        done(html2)
        return
    pattern = _re.compile(r"(<img\b[^>]*\bsrc\s*=\s*)([\"'])(https?://.*?)\2", _re.IGNORECASE)
    urls = []
    for match in pattern.finditer(html2):
        if match.group(3) not in urls:
            urls.append(match.group(3))
    if not urls:
        done(html2)
        return

    global _IMAGE_FETCH_POOL
    try:
        from concurrent.futures import ThreadPoolExecutor
        if _IMAGE_FETCH_POOL is None:
            _IMAGE_FETCH_POOL = ThreadPoolExecutor(max_workers=2)
        futures = {url: _IMAGE_FETCH_POOL.submit(_fetch_remote_image, url) for url in urls[:10]}
    except Exception as e:
        companion_logger.log(f"[Context Menu] Remote image fetch unavailable: {e}")
        done(html2)
        return

    from aqt.qt import QTimer
    import time as _time
    deadline = _time.monotonic() + 10

    def _finish():
        nonlocal html2
        try:
            from aqt import mw
            import hashlib as _hashlib
            if getattr(mw, "col", None) is None:
                done(html2)
                return
            replacements = {}
            for url, fut in futures.items():
                if not fut.done() or fut.cancelled():
                    continue
                try:
                    mime, data = fut.result()
                except Exception as e:
                    companion_logger.log(f"[Context Menu] Remote image fetch failed ({url[:60]}...): {e}")
                    continue
                if not data:
                    continue
                ext = _ext_for_mime(mime)
                fname = "pasted-" + _hashlib.sha256(data).hexdigest()[:12] + ext
                try:
                    replacements[url] = mw.col.media.write_data(fname, data)
                except Exception as e:
                    companion_logger.log(f"[Context Menu] Remote image import failed: {e}")
            if replacements:
                out = []
                last = 0
                for match in pattern.finditer(html2):
                    src = match.group(3)
                    if src in replacements:
                        out.append(html2[last:match.start(3)])
                        out.append(replacements[src])
                        last = match.end(3)
                out.append(html2[last:])
                html2 = "".join(out)
        except Exception as e:
            companion_logger.log(f"[Context Menu] Remote image localization failed: {e}")
        done(html2)

    def _poll():
        if all(f.done() for f in futures.values()) or _time.monotonic() > deadline:
            _finish()
        else:
            QTimer.singleShot(250, _poll)

    QTimer.singleShot(250, _poll)


# JavaScript snippet to extract the selected HTML content preserving styling/formatting
# and converting MathJax/LaTeX to Anki-style \(...\) and \[...\] delimiters.
JS_HTML_EXTRACTOR = r"""
(function() {
    var sel = window.getSelection();
    if (sel.rangeCount > 0) {
        var range = sel.getRangeAt(0).cloneRange();
        try {
        
        // Dedicated helper for Google search comments with double-escaping/unicode logic
        function decodeGoogleComment(s) {
            if (!s) return s;
            
            // 0. Decode unicode escapes first to avoid false-positives in command checks
            s = s.replace(/\\u([0-9a-fA-F]{4})/g, function(match, grp) {
                return String.fromCharCode(parseInt(grp, 16));
            });
            
            // 1. Halve doubled backslashes token-by-token (up to twice).
            // The previous whole-string heuristic kept mixed strings (some
            // commands single-, some double-escaped) doubled, and ignored
            // symbol commands (\\, \\%, \\{).
            for (var round = 0; round < 2; round++) {
                if (!/\\\\[a-zA-Z{}$%!,]/.test(s)) break;
                s = s.replace(/\\\\(?=[a-zA-Z{}$%!,])/g, '\\');
            }

            // 2. Decode HTML entities without parsing the result as markup.
            // (innerHTML on a div would turn a decoded &lt;b&gt; into a real
            // <b> element on the second pass and swallow it.)
            var temp = document.createElement("textarea");
            temp.innerHTML = s;
            s = temp.value;
            temp.innerHTML = s;
            s = temp.value;
            
            return s;
        }

        // Helper to sanitize text-mode latex accents like \^ to math-mode \hat
        // without corrupting LaTeX linebreaks followed by superscripts (\\^x).
        function sanitizeLatex(s) {
            if (!s) return s;
            s = s.replace(/(^|[^\\])\\\^\{/g, '$1\\hat{');
            s = s.replace(/(^|[^\\])\\\^([a-zA-Z0-9])/g, '$1\\hat{$2}');
            return s;
        }

        // Helper to extract LaTeX from various math elements
        function extractLatex(el) {
            if (el.tagName === 'ANKI-MATHJAX') {
                return el.getAttribute('data-formula') || el.getAttribute('data-math') || el.getAttribute('data-tex') || el.getAttribute('data-latex') || el.textContent || el.innerText || '';
            }
            if (el.classList && (el.classList.contains('math-block') || el.classList.contains('math-inline'))) {
                return el.getAttribute('data-math') || el.getAttribute('data-tex') || el.getAttribute('data-latex') || el.getAttribute('data-formula') || el.textContent || '';
            }
            var ann = el.querySelector('annotation[encoding="application/x-tex"]');
            if (ann && ann.textContent) {
                return ann.textContent.trim();
            }
            var dataLatex = el.getAttribute('data-tex') || el.getAttribute('data-latex') || el.getAttribute('data-math') || el.getAttribute('data-formula') || el.getAttribute('data-copylatex-latex');
            if (dataLatex) {
                return dataLatex.trim();
            }
            if (el.tagName === 'MJX-CONTAINER') {
                var next = el.nextElementSibling;
                if (next && next.tagName === 'SCRIPT' && (next.type || '').includes('math/tex')) {
                    return next.textContent.trim();
                }
                var scr = el.querySelector('script');
                if (scr && (scr.type || '').includes('math/tex')) {
                    return scr.textContent.trim();
                }
            }
            if (el.classList && (el.classList.contains('MathJax') || el.classList.contains('MathJax_Display') || el.classList.contains('mjx-chtml'))) {
                var id = el.id;
                if (id) {
                    var baseId = id.replace(/-Frame|-Element-\d+-Frame/g, '');
                    var scriptEl = document.getElementById(baseId);
                    if (scriptEl && scriptEl.tagName === 'SCRIPT') {
                        return scriptEl.textContent.trim();
                    }
                }
                var sib = el.nextElementSibling;
                while (sib) {
                    if (sib.tagName === 'SCRIPT' && (sib.type || '').includes('math/tex')) {
                        return sib.textContent.trim();
                    }
                    sib = sib.nextElementSibling;
                }
            }
            if (el.tagName === 'IMG') {
                var alt = el.getAttribute('alt');
                if (alt) {
                    var trimmed = alt.trim();
                    var match = trimmed.match(/^\{\\displaystyle\s*([\s\S]*?)\}$/);
                    if (match) return match[1].trim();
                    
                    var hasMathContext = el.classList && (
                        el.classList.contains('mwe-math-fallback-image-inline') ||
                        el.classList.contains('mwe-math-fallback-image-display') ||
                        el.classList.contains('tex') ||
                        el.classList.contains('latex') ||
                        el.classList.contains('math')
                    );
                    if (hasMathContext || trimmed.startsWith('\\') || trimmed.startsWith('$') || trimmed.startsWith('\\(') || trimmed.startsWith('\\[')) {
                        return trimmed;
                    }
                }
            }
            return null;
        }
        
        // Helper to determine display mode
        function isDisplayMode(el) {
            if (el.tagName === 'ANKI-MATHJAX') {
                return el.getAttribute('block') === 'true' || el.getAttribute('data-block') === 'true';
            }
            if (el.classList && el.classList.contains('math-block')) {
                return true;
            }
            if (el.tagName === 'MJX-CONTAINER') {
                return el.hasAttribute('display') || el.getAttribute('type') === 'display';
            }
            if (el.classList) {
                if (el.classList.contains('MathJax_Display') || el.classList.contains('mwe-math-fallback-image-display')) {
                    return true;
                }
                if (el.classList.contains('katex')) {
                    var parent = el.parentElement;
                    if (parent && (parent.classList.contains('katex-display') || parent.style.display === 'block')) {
                        return true;
                    }
                }
            }
            return el.getAttribute('display') === 'block';
        }

        var mathSelectors = "anki-mathjax, mjx-container, .katex, .MathJax, .MathJax_Display, .mjx-chtml, img, .math-block, .math-inline";
        // Scope candidates to the selection's subtree plus its ancestors;
        // scanning the whole (potentially huge) chat document is wasteful.
        var allMathElements = [];
        var rootEl = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
            ? range.commonAncestorContainer
            : range.commonAncestorContainer.parentElement;
        if (rootEl) {
            var anc = rootEl;
            while (anc && anc !== document.body) {
                if (anc.matches && anc.matches(mathSelectors)) allMathElements.push(anc);
                anc = anc.parentElement;
            }
            allMathElements = allMathElements.concat(Array.from(rootEl.querySelectorAll(mathSelectors)));
        }

        // 1. Expand the range to fully enclose any partially selected math elements
        allMathElements.forEach(function(el) {
            try {
                if (range.intersectsNode(el)) {
                    if (el.contains(range.startContainer)) {
                        range.setStartBefore(el);
                    }
                    if (el.contains(range.endContainer)) {
                        range.setEndAfter(el);
                    }
                }
            } catch (e) {}
        });

        // 2. Clone the expanded range contents
        var container = document.createElement("div");
        container.appendChild(range.cloneContents());

        // 3. Strip citation/source footnote/chip elements entirely
        var tagsToStrip = ["source-footnote", "sources-carousel-inline", "source-inline-chip", "button", "script", "style"];
        tagsToStrip.forEach(function(tag) {
            container.querySelectorAll(tag).forEach(function(n) { n.remove(); });
        });
        container.querySelectorAll(".source-inline-chip-container, .luminous-sources, .hide-from-message-actions").forEach(function(n) {
            n.remove();
        });

        // 3.5 Process LaTeX from Google UI comments (TgQPHd / data-xpm-latex format)
        var commentWalker = document.createTreeWalker(container, NodeFilter.SHOW_COMMENT, null);
        var commentNodes = [];
        var cNode;
        while (cNode = commentWalker.nextNode()) {
            commentNodes.push(cNode);
        }
        commentNodes.forEach(function(node) {
            var val = node.nodeValue || "";
            var match = val.match(/data-(?:xpm-)?(?:latex|tex|formula|math)(?:\s*\\?u003d|\s*\\?=\s*|=)\s*(?:\\&quot;|&quot;|\\\"|\"|\\\'|\')([\s\S]*?)(?:\\&quot;|&quot;|\\\"|\"|\\\'|\')/);
            if (match) {
                var latex = sanitizeLatex(decodeGoogleComment(match[1]));
                
                var parent = node.parentNode;
                if (latex && latex.trim() && parent) {
                    var isMathParent = false;
                    var tagName = parent.tagName.toUpperCase();
                    if (tagName === "SPAN" || tagName === "DIV") {
                        var hasText = false;
                        for (var i = 0; i < parent.childNodes.length; i++) {
                            var child = parent.childNodes[i];
                            if (child.nodeType === Node.TEXT_NODE && child.nodeValue.trim() !== "") {
                                hasText = true;
                                break;
                            }
                        }
                        if (!hasText && parent !== container) {
                            isMathParent = true;
                        }
                    }
                    
                    var isBlock = isDisplayMode(parent);
                    var replacement = isBlock ? ("\\[" + latex + "\\]") : ("\\(" + latex + "\\)");
                    
                    var replacementNode = document.createTextNode(replacement);
                    replacementNode.__ankiCompanionMath = true;
                    if (isMathParent) {
                        parent.replaceWith(replacementNode);
                    } else {
                        var prev = node.previousElementSibling;
                        if (prev && prev.matches && prev.matches(mathSelectors)) {
                            prev.parentNode.removeChild(prev);
                        }
                        node.replaceWith(replacementNode);
                    }
                }
            }
        });

        // 4. Process math elements inside the cloned container
        var mathElements = Array.from(container.querySelectorAll(mathSelectors));
        mathElements.forEach(function(el) {
            if (container.contains(el)) {
                var latex = sanitizeLatex(decodeGoogleComment(extractLatex(el) || ""));
                if ((!latex || !latex.trim()) && el.classList && (el.classList.contains('katex') || el.classList.contains('MathJax') || el.classList.contains('MathJax_Display') || el.classList.contains('mjx-chtml'))) {
                    // HTML-only rendered math with no recoverable source:
                    // keep its visible text instead of deleting the formula
                    // when the artifact-stripping step runs below.
                    var fb = el.querySelector('.katex-html');
                    var fbText = ((fb ? fb.textContent : el.textContent) || "").replace(/\s+/g, " ").trim();
                    if (fbText) latex = sanitizeLatex(fbText);
                }
                if (latex && latex.trim()) {
                    var isBlock = isDisplayMode(el);
                    var replacement = isBlock ? ("\\[" + latex + "\\]") : ("\\(" + latex + "\\)");
                    var mathNode = document.createTextNode(replacement);
                    mathNode.__ankiCompanionMath = true;
                    el.replaceWith(mathNode);
                }
            }
        });

        // 5. Strip remaining math rendering artifacts
        var artifacts = container.querySelectorAll("script, style, math, .katex-mathml, mjx-assistive-mml, annotation, semantics, .katex-html, .katex-fallback");
        artifacts.forEach(function(node) {
            node.remove();
        });
        
        // Remove ALL comment nodes to prevent comment garbage
        var remainingComments = [];
        var walkComments = document.createTreeWalker(container, NodeFilter.SHOW_COMMENT, null);
        var cNode;
        while (cNode = walkComments.nextNode()) {
            remainingComments.push(cNode);
        }
        remainingComments.forEach(function(node) {
            if (node.parentNode) {
                node.parentNode.removeChild(node);
            }
        });

        // 6. Walk text nodes and replace $...$ and $$...$$
        var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null);
        var textNodes = [];
        var node;
        while (node = walker.nextNode()) {
            textNodes.push(node);
        }
        textNodes.forEach(function(n) {
            // Never rescan text we generated for math, code, or script/style.
            if (n.__ankiCompanionMath) return;
            var parent = n.parentElement;
            if (parent) {
                if (parent.closest && parent.closest('code, pre, script, style')) return;
                var tagName = parent.tagName.toUpperCase();
                if (tagName === "SCRIPT" || tagName === "STYLE" || tagName === "CODE" || tagName === "PRE") return;
            }
            var text = n.nodeValue || "";
            var updated = text.replace(/\$\$(?=\S)([\s\S]*?\S)\$\$(?!\d)/g, "\\[$1\\]");
            updated = updated.replace(/\$(?![0-9])(?=\S)([\s\S]*?\S)\$(?![0-9])/g, "\\($1\\)");
            if (updated !== text) {
                n.nodeValue = updated;
            }
        });

        // 7. Sanitize HTML tags and strip all non-whitelisted attributes
        var allowedTags = ["P", "SPAN", "BR", "B", "STRONG", "I", "EM", "U", "CODE", "PRE", "UL", "OL", "LI", "SUB", "SUP", "A", "DIV", "H1", "H2", "H3", "H4", "H5", "H6", "IMG", "TABLE", "TBODY", "THEAD", "TFOOT", "TR", "TD", "TH", "CAPTION", "COL", "COLGROUP", "BLOCKQUOTE", "HR", "S", "DEL", "STRIKE", "ANKI-MATHJAX"];
        
        var ALLOWED_STYLE_PROPS = ["color", "background-color", "font-weight", "font-style", "text-decoration", "text-align", "font-size"];
        function sanitizeStyleValue(value) {
            var kept = [];
            (value || "").split(";").forEach(function(decl) {
                var idx = decl.indexOf(":");
                if (idx === -1) return;
                var prop = decl.slice(0, idx).trim().toLowerCase();
                var val = decl.slice(idx + 1).trim();
                if (ALLOWED_STYLE_PROPS.indexOf(prop) === -1) return;
                if (!val || val.length > 80) return;
                if (/url\(|expression|javascript:|vbscript:|[<>]/i.test(val)) return;
                kept.push(prop + ": " + val);
            });
            return kept.join("; ");
        }

        function sanitizeNode(root) {
            // Iterative post-order walk: deep AI-page DOMs can exhaust the
            // call stack with the previous recursive version.
            var stack = [{node: root, visited: false}];
            while (stack.length) {
                var frame = stack.pop();
                var node = frame.node;
                if (!frame.visited) {
                    stack.push({node: node, visited: true});
                    var children = Array.from(node.childNodes || []);
                    for (var i = children.length - 1; i >= 0; i--) {
                        if (children[i].nodeType === Node.ELEMENT_NODE) {
                            stack.push({node: children[i], visited: false});
                        }
                    }
                    continue;
                }
                if (node.nodeType !== Node.ELEMENT_NODE) continue;
                var tagName = node.tagName.toUpperCase();
                if (allowedTags.indexOf(tagName) === -1) {
                    var frag = document.createDocumentFragment();
                    while (node.firstChild) {
                        frag.appendChild(node.firstChild);
                    }
                    node.replaceWith(frag);
                } else {
                    var attrs = Array.from(node.attributes || []);
                    attrs.forEach(function(attr) {
                        var attrName = attr.name.toLowerCase();
                        if (tagName === "A" && attrName === "href") {
                            var href = (attr.value || "").trim();
                            var scheme = href.match(/^([a-z][a-z0-9+.-]*):/i);
                            if (scheme && !/^(https?|mailto)$/i.test(scheme[1])) {
                                node.removeAttribute(attr.name);
                            }
                        } else if (tagName === "IMG" && attrName === "src") {
                            var srcVal = (attr.value || "").trim();
                            var srcScheme = srcVal.match(/^([a-z][a-z0-9+.-]*):/i);
                            if (srcScheme) {
                                var isSafeImg = /^(https?)$/i.test(srcScheme[1]) || /^data:image\//i.test(srcVal);
                                if (!isSafeImg) {
                                    node.removeAttribute(attr.name);
                                }
                            }
                        } else if (tagName === "IMG" && (attrName === "alt" || attrName === "width" || attrName === "height")) {
                            // keep
                        } else if (tagName === "TABLE" && attrName === "border") {
                            // keep border
                        } else if ((tagName === "TD" || tagName === "TH") && (attrName === "colspan" || attrName === "rowspan")) {
                            // keep colspan and rowspan
                        } else if ((tagName === "COL" || tagName === "COLGROUP") && attrName === "span") {
                            // keep span
                        } else if (tagName === "ANKI-MATHJAX" && (attrName === "block" || attrName === "data-formula")) {
                            // keep block and data-formula
                        } else if (attrName === "style") {
                            var cleaned = sanitizeStyleValue(attr.value);
                            if (cleaned) node.setAttribute("style", cleaned);
                            else node.removeAttribute(attr.name);
                        } else {
                            node.removeAttribute(attr.name);
                        }
                    });
                }
            }
        }

        Array.from(container.childNodes).forEach(sanitizeNode);
        
        return container.innerHTML;
        } catch (e) {
            return "";
        }
    }
    return "";
})();
"""

def sanitize_latex_in_text(text: str) -> str:
    """Convert text-mode \\^ to \\hat only inside math spans.

    Applying this to the whole HTML string would corrupt prose/code/URLs
    that legitimately contain a backslash-circumflex. Negative lookbehind
    preserves LaTeX line breaks followed by superscripts (\\\\^x).
    """
    if not isinstance(text, str):
        return text

    def _fix(inner):
        inner = _re.sub(r'(?<!\\)\\\^\{', r'\\hat{', inner)
        return _re.sub(r'(?<!\\)\\\^([a-zA-Z0-9])', r'\\hat{\1}', inner)

    def _repl(match):
        whole = match.group(0)
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        opener = r"\(" if whole.startswith(r"\(") else r"\["
        closer = r"\)" if opener == r"\(" else r"\]"
        return opener + _fix(inner) + closer

    return _re.sub(r'\\\((.*?)\\\)|\\\[(.*?)\\\]', _repl, text, flags=_re.DOTALL)

def _snapshot_selected_text(webview):
    try:
        page = webview.page()
        return page.selectedText() or "" if page is not None else ""
    except Exception:
        return ""


def _run_extraction(webview, callback, label):
    """Run the HTML extractor with a deadline and exception logging."""
    from aqt.qt import QTimer
    state = {"done": False}

    def _done(result):
        if state["done"]:
            return
        state["done"] = True
        try:
            callback(result)
        except Exception as e:
            companion_logger.log(f"[Context Menu] {label} failed: {e}")

    try:
        page = webview.page()
    except Exception as e:
        companion_logger.log(f"[Context Menu] {label}: page unavailable ({e})")
        return
    if page is None:
        companion_logger.log(f"[Context Menu] {label}: page unavailable")
        return
    try:
        page.runJavaScript(JS_HTML_EXTRACTOR, _done)
    except Exception as e:
        companion_logger.log(f"[Context Menu] {label}: JS dispatch failed ({e})")
        return

    def _timeout():
        if not state["done"]:
            companion_logger.log(f"[Context Menu] {label}: extraction timed out after 8s")

    QTimer.singleShot(8000, _timeout)


def on_add_to_new_card(webview):
    snapshot_text = _snapshot_selected_text(webview)

    def callback(selected_html):
        if not selected_html:
            if not snapshot_text or not snapshot_text.strip():
                companion_logger.log("[Context Menu] Add to new card: selection is empty.")
                return
            selected_html = _fallback_plain_to_html(snapshot_text)
        elif not selected_html.strip():
            return

        selected_html = sanitize_latex_in_text(selected_html)
        def _proceed(localized_html):
            selected_html = localized_html

            from aqt import mw, dialogs

            current_deck_id = None
            if getattr(mw, "state", None) == "review" and hasattr(mw, 'reviewer') and mw.reviewer.card:
                card = mw.reviewer.card
                current_deck_id = card.odid if (hasattr(card, 'odid') and card.odid) else card.did

            add_cards = dialogs.open("AddCards", mw)
            editor = getattr(add_cards, "editor", None)
            note = getattr(editor, "note", None) if editor is not None else None
            if not note:
                companion_logger.log("[Context Menu] Add to new card: no note available in AddCards.")
                return

            keys = list(note.keys())
            if not keys:
                companion_logger.log("[Context Menu] Add to new card: note has no fields.")
                return

            # Never append to (or overwrite) a draft the user already typed
            # (including media-only drafts like <img> or [sound:...]).
            def _has_content(value):
                val = value or ""
                if _re.sub(r"<[^>]+>", "", val).strip():
                    return True
                return bool(_re.search(r"<(?:img|audio|video|object|embed)\b|\[sound:", val, _re.IGNORECASE))

            if any(_has_content(note[field_name]) for field_name in keys):
                companion_logger.log("[Context Menu] Add to new card: AddCards already has unsaved content; leaving it untouched.")
                try:
                    from aqt.utils import tooltip
                    tooltip("AddCards already has unsaved text — clear it first, or paste manually.")
                except Exception:
                    pass
                return

            if current_deck_id:
                if hasattr(add_cards, 'set_deck'):
                    try:
                        add_cards.set_deck(current_deck_id)
                    except Exception as e:
                        companion_logger.log(f"[Context Menu] set_deck failed: {e}")
                else:
                    chooser = getattr(add_cards, 'deck_chooser', getattr(add_cards, 'deckChooser', None))
                    if chooser and hasattr(chooser, 'selected_deck_id'):
                        try:
                            chooser.selected_deck_id = current_deck_id
                        except Exception:
                            pass

            first_field = keys[0]
            note[first_field] = selected_html
            try:
                if hasattr(editor, "loadNoteKeepingFocus"):
                    editor.loadNoteKeepingFocus()
                elif hasattr(editor, "load_note"):
                    editor.load_note(note)
            except Exception as e:
                companion_logger.log(f"[Context Menu] Add to new card reload failed: {e}")
            companion_logger.log(f"[Context Menu] Added selection to new card window (field: {first_field})")

        _localize_selected_images_async(selected_html, _proceed)
    _run_extraction(webview, callback, "Add to new card")


def patch(add_fields_mod, dock_web_view_mod=None):
    if getattr(add_fields_mod, "_companion_context_patched", False):
        companion_logger.log("[Context Menu Patch] Already applied; skipping.")
        return
    companion_logger.log("[Context Menu Patch] Patching context_menu for rich/HTML paste support...")

    # Resolve every original before assigning anything, so a missing target
    # attribute cannot leave the module half-patched.
    original_context_menu = add_fields_mod.context_menu
    original_add_text_to_card = add_fields_mod._add_text_to_card
    original_add_context_menu = getattr(add_fields_mod, "add_context_menu", None)
    original_dock_context_menu = None
    original_restore_clipboard = None
    if dock_web_view_mod is not None:
        original_dock_context_menu = getattr(dock_web_view_mod.ResizableWebView, "contextMenu", None)
        original_restore_clipboard = getattr(dock_web_view_mod.ResizableWebView, "restore_clipboard", None)

    def patched_add_context_menu(webview, menu, *args, **kwargs):
        # Call original first to add field actions
        if original_add_context_menu:
            original_add_context_menu(webview, menu, *args, **kwargs)
        
        from aqt import mw, QAction
        from aqt.qt import QWebEnginePage

        cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
        if not cfg.get("enable_add_to_new_card", True):
            return

        # The target's "Add text to card" entry is a SUBMENU (paste-mode
        # toggles). Renaming it and reconnecting `triggered` does nothing:
        # Qt never emits triggered for an action that has a submenu, so the
        # feature was dead. Insert a real action before it and keep the
        # submenu (with its correct label) below.
        replaced = False
        for action in menu.actions():
            text = action.text().lower()
            if text.strip().endswith("add text to card"):
                new_card_action = QAction("Add to new card", menu)
                new_card_action.triggered.connect(lambda: on_add_to_new_card(webview))
                try:
                    menu.insertAction(action, new_card_action)
                except Exception:
                    menu.addAction(new_card_action)
                replaced = True
                companion_logger.log("[Context Menu] Inserted 'Add to new card' action above paste-mode submenu")
                break

        # Fallback: if not found but selection exists, add it as a new item
        if not replaced:
            try:
                copy_enabled = webview.pageAction(QWebEnginePage.WebAction.Copy).isEnabled()
            except Exception:
                copy_enabled = False
            if copy_enabled:
                menu.addSeparator()
                new_card_action = QAction("Add to new card", menu)
                new_card_action.triggered.connect(lambda: on_add_to_new_card(webview))
                menu.addAction(new_card_action)

    def patched_context_menu(note, webview, field, *args, **kwargs):
        global _HINTS_PRESERVATION_ENABLED
        from aqt import mw
        cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
        hints_enabled = bool(cfg.get("enable_right_click_hints_preservation", True))
        # Publish the decision on the main thread; the background writer
        # reads this instead of touching addonManager off-thread.
        _HINTS_PRESERVATION_ENABLED = hints_enabled
        if not hints_enabled:
            return original_context_menu(note, webview, field, *args, **kwargs)

        # Snapshot now: by callback time the selection/card may have changed.
        snapshot_text = _snapshot_selected_text(webview)
        if not snapshot_text or not snapshot_text.strip():
            return

        # Honour the target's own simple/rich paste-mode choice instead of
        # always forcing rich extraction when hints preservation is on.
        try:
            target_pkg = add_fields_mod.__name__.split(".")[0]
            target_cfg = mw.addonManager.getConfig(target_pkg) or {}
        except Exception:
            target_cfg = {}
        if target_cfg.get("is_simple_paste_mode", True):
            selected_html = _fallback_plain_to_html(snapshot_text)
            companion_logger.log(f"[Context Menu] Sending plain text to field '{field}' ({len(selected_html)} chars)")
            add_fields_mod.launch_bg_note_processing(note, field, selected_html)
            return

        def callback(selected_html):
            if not selected_html:
                companion_logger.log("[Context Menu] JS returned empty selection; falling back to snapshot text")
                selected_html = _fallback_plain_to_html(snapshot_text)

            if not selected_html or not selected_html.strip():
                companion_logger.log(f"[Context Menu] Selection is empty. No text sent to field '{field}'.")
                return

            selected_html = sanitize_latex_in_text(selected_html)
            def _proceed(localized_html):
                selected_html = localized_html
                companion_logger.log(f"[Context Menu] Sending processed text to field '{field}' ({len(selected_html)} chars)")
                add_fields_mod.launch_bg_note_processing(note, field, selected_html)

            _localize_selected_images_async(selected_html, _proceed)
        _run_extraction(webview, callback, "Paste to field")

    def patched_add_text_to_card(note, field, selected, col):
        # Runs on a CollectionOp background thread: use the decision captured
        # on the main thread, never mw.addonManager here.
        if not _HINTS_PRESERVATION_ENABLED:
            return original_add_text_to_card(note, field, selected, col)

        original_field_val = note[field] or ""
        base_text, hints_blocks = _extract_ai_hints_blocks(original_field_val)
        hints_block = "".join(hints_blocks)

        add_br = "<br>" if base_text.strip() != "" else ""
        selected_formatted = _format_selected_for_field(selected)
        new_base_text = base_text + add_br + selected_formatted

        if hints_block:
            sep = ""
            if new_base_text.strip() and not new_base_text.rstrip().lower().endswith(("<br>", "<br/>", "<br />")):
                sep = "<br>"
            note[field] = new_base_text + sep + hints_block
        else:
            note[field] = new_base_text

        return col.update_note(note)

    add_fields_mod.add_context_menu = patched_add_context_menu
    if dock_web_view_mod is not None:
        dock_web_view_mod.add_context_menu = patched_add_context_menu

    if dock_web_view_mod is not None and original_dock_context_menu is not None:
        def new_dock_context_menu(self, webview, menu, *args, **kwargs):
            try:
                before_actions = set(menu.actions())
            except Exception:
                before_actions = set()
            original_dock_context_menu(self, webview, menu, *args, **kwargs)
            # Actions the target just added are parented to long-lived objects
            # by the target; reparent them to this menu so they die with it
            # instead of accumulating on mw/webview for the whole session.
            try:
                for act in menu.actions():
                    if act not in before_actions:
                        try:
                            act.setParent(menu)
                        except Exception:
                            pass
            except Exception:
                pass

            selected = _snapshot_selected_text(webview)
            if not selected or not selected.strip():
                return
            from aqt import mw, QAction
            cfg = mw.addonManager.getConfig(__name__.split(".")[0]) or {}
            if not cfg.get("enable_explain_cloze", True):
                return

            cloze_action = QAction("🤖Explain cloze with AnkiTerminator", menu)

            def _explain_cloze_inner(selected_text):
                processed_text = selected_text

                def raw_cloze_replacer(match):
                    hint = match.group(2)
                    return f"[{hint.strip()}]" if hint and hint.strip() else "[...]"

                processed_text = _re.sub(
                    r'\{\{c\d+::(.*?)(?:::(.*?))?\}\}',
                    raw_cloze_replacer, processed_text, flags=_re.IGNORECASE | _re.DOTALL,
                )

                # Censor every cloze answer present in the relevant note, not
                # just the current card's: other deletions are revealed too.
                notes = []
                try:
                    if getattr(mw, "state", None) == "review" and hasattr(mw, 'reviewer') and mw.reviewer.card:
                        notes = [mw.reviewer.card.note()]
                    else:
                        editor = getattr(mw, "editor", None)
                        editor_note = getattr(editor, "note", None) if editor is not None else None
                        if editor_note is not None:
                            notes = [editor_note]
                except Exception:
                    notes = []

                replacements = {}
                for note_obj in notes:
                    try:
                        field_values = list(note_obj.items())
                    except Exception:
                        continue
                    numbers = set()
                    for _fname, fvalue in field_values:
                        for m in _re.finditer(r'\{\{c(\d+)::', fvalue or "", flags=_re.IGNORECASE):
                            numbers.add(int(m.group(1)))
                    for num in sorted(numbers):
                        cloze_pattern = _re.compile(
                            r'\{\{c' + str(num) + r'::(.*?)(?:::(.*?))?\}\}',
                            flags=_re.IGNORECASE | _re.DOTALL,
                        )
                        for _fname, fvalue in field_values:
                            for match in cloze_pattern.finditer(fvalue or ""):
                                ans_clean = _normalize_cloze_answer(match.group(1))
                                hint = (match.group(2) or "").strip()
                                if ans_clean and ans_clean not in replacements:
                                    replacements[ans_clean] = f"[{hint}]" if hint else "[...]"

                for ans, replacement_text in sorted(replacements.items(), key=lambda kv: len(kv[0]), reverse=True):
                    processed_text = _replace_standalone_text(processed_text, ans, replacement_text)

                self.explain_with_ankiteminator(processed_text)

            def explain_cloze(selected_text):
                try:
                    _explain_cloze_inner(selected_text)
                except Exception as e:
                    companion_logger.log(f"[Explain Cloze] Failed: {e}")

            cloze_action.triggered.connect(
                lambda _, selected_text=selected: explain_cloze(selected_text)
            )
            menu.addAction(cloze_action)

        dock_web_view_mod.ResizableWebView.contextMenu = new_dock_context_menu

    # The target's restore_clipboard blindly overwrites the clipboard with
    # its pre-send snapshot; if the user copied something else in between,
    # that copy is clobbered. Only restore while the clipboard still holds
    # the prompt the target itself put there.
    if dock_web_view_mod is not None and original_restore_clipboard is not None:
        def patched_restore_clipboard(self, *args, **kwargs):
            try:
                clipboard = getattr(self, "clipboard", None)
                expected = getattr(self, "auto_send_prompt_text", None)
                if clipboard is not None and expected and clipboard.text() != expected:
                    companion_logger.log("[Context Menu] Skipping stale clipboard restore (clipboard changed since send).")
                    try:
                        self.original_clipboard_data = None
                    except Exception:
                        pass
                    return
            except Exception:
                pass
            return original_restore_clipboard(self, *args, **kwargs)

        patched_restore_clipboard._companion_restore_patched = True
        dock_web_view_mod.ResizableWebView.restore_clipboard = patched_restore_clipboard

    add_fields_mod.context_menu = patched_context_menu
    add_fields_mod._add_text_to_card = patched_add_text_to_card
    add_fields_mod._companion_context_patched = True
    companion_logger.log("[Context Menu Patch] Successfully patched context_menu, _add_text_to_card, and ResizableWebView contextMenu!")
