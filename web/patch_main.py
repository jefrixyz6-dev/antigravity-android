#!/usr/bin/env python3
"""
web/patch_main.py - Dynamic patcher for web/main.js.

Locates the Appearance settings block and injects the Desktop Mode toggle
if not already present. Safe, idempotent, and resilient to upstream changes.
"""

import sys
import os
import re

def patch_terminal_not_found(content):
    """Stop LSTerminalProcess from looping 'Connection lost. Reconnecting...' forever on NotFound (code 5)."""
    marker = "Terminal session ended (not found on server)."
    if marker in content:
        print("[web-patch] Terminal NotFound guard already present in main.js")
        return content, True

    pattern = re.compile(
        r'(catch\(([A-Za-z0-9_$]+)\)\{[A-Za-z0-9_$]+\(\);if\(([A-Za-z0-9_$]+)\.isDisposed\|\|\2 instanceof Error&&\2\.name==="AbortError"\)break;)'
        r'(?=[A-Za-z0-9_$]+\|\|\3\.recordError\?\.\("terminal_stream_lost")'
    )
    m = pattern.search(content)
    if not m:
        print("[web-patch] warning: LSTerminalProcess catch block not matched; skipping terminal NotFound patch", file=sys.stderr)
        return content, False

    err_var = m.group(2)
    proc_var = m.group(3)
    guard = (
        f'if(typeof {err_var}==="object"&&{err_var}!==null&&"name"in {err_var}'
        f'&&{err_var}.name==="ConnectError"&&{err_var}.code===5)'
        f'{{{proc_var}.onDataEmitter.fire("\\r\\n\\u001b[31m{marker}\\u001b[0m\\r\\n");'
        f'{proc_var}.exitCode=1;{proc_var}.onExitEmitter.fire(1);{proc_var}.dispose();return}}'
    )
    patched = content[:m.end()] + guard + content[m.end():]
    print("[web-patch] Successfully patched LSTerminalProcess NotFound reconnect guard into main.js")
    return patched, True


def patch_amoled_dark_theme(content):
    """Switch the default dark theme seed, Default Dark preset, and pure-black sidebar to AMOLED #000000."""
    changed = False

    # 1. Default dark theme seed: SY={background:"#101010",foreground:"#cccccc",primary:"#007acc"}
    seed_pattern = re.compile(
        r'(background:"#F9F9F9",foreground:"#101010",primary:"#007acc"\},[A-Za-z0-9_$]+=\{background:)"#101010"(,foreground:"#cccccc",primary:"#007acc"\})'
    )
    if seed_pattern.search(content):
        content = seed_pattern.sub(r'\1"#000000"\2', content, count=1)
        changed = True
        print("[web-patch] Patched default dark theme seed background to AMOLED #000000")

    # 2. Settings Appearance preset: "Default Dark":{background:"#101010",foregroundOverride:"#cccccc"
    preset_pattern = re.compile(
        r'("Default Dark":\{background:)"#101010"(,foregroundOverride:"#cccccc")'
    )
    if preset_pattern.search(content):
        content = preset_pattern.sub(r'\1"#000000"\2', content, count=1)
        changed = True
        print("[web-patch] Patched 'Default Dark' theme preset to AMOLED #000000")

    # 3. Make --sidebar pure #000000 too when active dark background is pure black (#000000)
    sidebar_pattern = re.compile(
        r'([A-Za-z0-9_$]+)=`color-mix\(in srgb, \$\{([A-Za-z0-9_$]+)\} \$\{([A-Za-z0-9_$]+)\}, \$\{([A-Za-z0-9_$]+)\}\)`;'
        r'document\.documentElement\.style\.setProperty\("--sidebar",\1\);'
    )
    sm = sidebar_pattern.search(content)
    if sm and 'setProperty("--sidebar",h==="#000000"' not in content:
        q_var = sm.group(1)
        rep = sm.group(0).replace(
            f'setProperty("--sidebar",{q_var});',
            f'setProperty("--sidebar",h==="#000000"?"#000000":{q_var});',
        )
        content = content[:sm.start()] + rep + content[sm.end():]
        changed = True
        print("[web-patch] Patched --sidebar to use pure #000000 in AMOLED dark mode")

    return content, changed


def patch_main(file_path):
    if not os.path.isfile(file_path):
        print(f"[web-patch] file not found: {file_path}", file=sys.stderr)
        return False

    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    changed = False
    if "Desktop Mode" in content or "ag_desktop_mode" in content:
        print("[web-patch] Desktop Mode toggle already present in main.js")
    else:
        # 1. State hook injection pattern in Appearance component:
        # Matches: var C=g!==3,D=g!==2,E=F=>G=>{F===t&&v(G)}; or legacy var B=f!==3,C=f!==2,D=E=>G=>{E===r&&u(G)};
        hook_pattern = re.compile(r'(var\s+[A-Za-z0-9_$]+=[A-Za-z0-9_$]+!==3,\s*[A-Za-z0-9_$]+=[A-Za-z0-9_$]+!==2,\s*[A-Za-z0-9_$]+=[A-Za-z0-9_$]+=>\s*[A-Za-z0-9_$]+=>\{.*?\};)')
        hook_match = hook_pattern.search(content)

        # 2. JSX Theme element injection: find Theme element in Appearance
        theme_idx = content.find('{label:"Theme"')
        theme_match = None
        react_id = "A"
        if theme_idx != -1:
            # Search backwards within a reasonable window (e.g. 100 chars) for createElement
            window_start = max(0, theme_idx - 100)
            window_end = min(len(content), theme_idx + 500)
            window_text = content[window_start:window_end]
            theme_pattern = re.compile(
                r'([A-Za-z0-9_$]+)\.createElement\(([A-Za-z0-9_$]+),\{label:"Theme",.*?onSelect:[A-Za-z0-9_$]+\}\)'
            )
            theme_match = theme_pattern.search(window_text)
            if theme_match:
                react_id = theme_match.group(1)

        if not hook_match or not theme_match:
            print(f"[web-patch] patterns not matched: hook={bool(hook_match)}, theme={bool(theme_match)}", file=sys.stderr)
            return False

        orig_hook = hook_match.group(1)
        injected_hook = (
            f"var [isDesktop,setIsDesktop]=(0,{react_id}.useState)(()=>{{"
            "try{if(window.Android&&typeof window.Android.isDesktopMode==='function')return window.Android.isDesktopMode();"
            "var s=localStorage.getItem('ag_desktop_mode');return s===null?!1:s==='true'}catch(_){return !1}});"
            f"var onDesktopToggle=(0,{react_id}.useCallback)(v=>{{"
            "setIsDesktop(v);try{localStorage.setItem('ag_desktop_mode',String(v));"
            "if(window.Android&&typeof window.Android.setDesktopMode==='function')window.Android.setDesktopMode(v)}catch(_){}},[]);"
            + orig_hook
        )

        # Detect switch and setting item components
        # Look for setting item component used with rightElement or contrast setting
        item_comp = "v3"
        switch_comp = "dX"
        re_idx = content.find('rightElement:')
        if re_idx != -1:
            re_window = content[max(0, re_idx - 150):min(len(content), re_idx + 150)]
            item_m = re.search(r'([A-Za-z0-9_$]+)\.createElement\(([A-Za-z0-9_$]+),\{label:[^,]+,description:[^,]+,rightElement:', re_window)
            if item_m:
                item_comp = item_m.group(2)
            sw_m = re.search(r'rightElement:[A-Za-z0-9_$]+\.createElement\(([A-Za-z0-9_$]+),\{checked:', re_window)
            if sw_m:
                switch_comp = sw_m.group(1)

        orig_theme = theme_match.group(0)
        injected_theme = (
            orig_theme
            + f',{react_id}.createElement({item_comp},{{label:"Desktop Mode",description:"Use desktop viewport and user agent for the workspace",'
            + f'rightElement:{react_id}.createElement({switch_comp},{{checked:isDesktop,onCheckedChange:onDesktopToggle}})}})'
        )

        content = content.replace(orig_hook, injected_hook, 1)
        content = content.replace(orig_theme, injected_theme, 1)
        changed = True
        print("[web-patch] Successfully patched Desktop Mode toggle into main.js (mobile by default, English)")

    content, term_ok = patch_terminal_not_found(content)
    if term_ok:
        changed = True

    content, amoled_ok = patch_amoled_dark_theme(content)
    if amoled_ok:
        changed = True

    if changed:
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)

    return True

if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "main.js")
    if not patch_main(path):
        sys.exit(1)
