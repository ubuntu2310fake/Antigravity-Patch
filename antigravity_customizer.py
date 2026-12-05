#!/usr/bin/env python3
"""
Antigravity Tools & Appearance Customizer (Cross-Platform: Windows / macOS / Linux)
Zero-dependency Python 3.9+ script that safely patches Antigravity's app.asar
(with automatic backup & restore) to add:
  - Native "Antigravity Tools by TruongHieu" tab inside Antigravity Settings
  - Custom Theme profiles (Default, custom named themes)
  - Custom Wallpaper (blur, brightness, overlay darkness, glass opacity, fit mode)
  - Custom UI mode: Default vs WinUI3 (Fluent) + App Shell Pro FX (gliding sidebar
    slider, page transitions, top progress bar, WinUI3 dropdowns & toggle switches)
  - Typography & Layout tweaks (UI font, Monospace code font, font scale, chat width,
    accent color, compact sidebar, hide scrollbars, window opacity)
  - Multi-Profile Browser (Shared / Per-Tab Isolated / Named Profiles)
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

PATCH_MARKER = "/* __AG_CUSTOM_APPEARANCE_HOOK_V66__ */"
PRELOAD_MARKER = "/* __AG_TOOLS_PRELOAD_V1__ */"
WCV_MARKER = "/* __AG_WCV_MULTIPROFILE_V1__ */"

DEFAULT_CONFIG = {
    "enabled": True,
    "imagePath": "",
    "blur": 0,
    "brightness": 1.0,
    "overlayAlpha": 0.08,
    "panelAlpha": 0.42,
    "glassBlur": False,
    "size": "cover",
    "position": "center",
    "fontScale": 100,
    "customFont": "",
    "customMonoFont": "",
    "chatWidth": "default",
    "compactSidebar": False,
    "accentColor": "",
    "hideScrollbars": False,
    "windowOpacity": 1.0,
    "uiStyle": "default",
    "language": "vi",
    "timeFormat": "24h",
    "browserProfileMode": "shared",
    "browserActiveProfile": "Default",
    "browserProfiles": ["Default", "Admin", "Teacher", "Student", "Guest"],
}


def _linux_desktop_dirs() -> list[Path]:
    dirs: list[Path] = []
    xdg_data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    dirs.append(xdg_data_home / "applications")
    xdg_data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    for d in xdg_data_dirs.split(":"):
        if d:
            dirs.append(Path(d) / "applications")
    dirs.extend([
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        xdg_data_home / "flatpak" / "exports" / "share" / "applications",
        Path.home() / "Desktop",
    ])
    # Deduplicate preserving order
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        try:
            rd = d.resolve()
        except Exception:
            rd = d
        if rd not in seen:
            seen.add(rd)
            out.append(d)
    return out


def _linux_find_desktop_files() -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for d in _linux_desktop_dirs():
        if not d.exists():
            continue
        try:
            for p in d.glob("*.desktop"):
                name_low = p.name.lower()
                if "antigravity" in name_low and "original" not in name_low:
                    if p not in seen:
                        seen.add(p)
                        found.append(p)
        except Exception:
            pass
    return found


def _parse_desktop_entry(path: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    try:
        in_main = False
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("["):
                in_main = (line == "[Desktop Entry]")
                continue
            if in_main and "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
    except Exception:
        pass
    return info


def _resolve_asar_from_bin(bin_path: Path) -> Path | None:
    try:
        rp = bin_path.resolve()
        for parent in [rp.parent, rp.parent.parent]:
            cand = parent / "resources" / "app.asar"
            if cand.exists():
                return cand
            cand2 = parent / "Contents" / "Resources" / "app.asar"
            if cand2.exists():
                return cand2
        # If it's a shell wrapper script on Linux/macOS, inspect paths inside
        if rp.is_file() and rp.stat().st_size < 65536:
            txt = rp.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r'(/[^\s"\';]+)', txt):
                p = Path(m.group(1))
                for cand in [p / "resources" / "app.asar", p.parent / "resources" / "app.asar", p.parent.parent / "Contents" / "Resources" / "app.asar"]:
                    if cand.exists():
                        return cand
    except Exception:
        pass
    return None


def detect_asar_path() -> Path:
    """Auto-detect Antigravity's app.asar across Windows, macOS, and Linux."""
    system = platform.system()
    candidates: list[Path] = []

    if system == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        if local_app:
            candidates.append(Path(local_app) / "Programs" / "Antigravity" / "resources" / "app.asar")
        candidates.append(Path(prog_files) / "Antigravity" / "resources" / "app.asar")
        candidates.append(Path(prog_x86) / "Antigravity" / "resources" / "app.asar")
    elif system == "Darwin":
        candidates.extend([
            Path("/Applications/Antigravity.app/Contents/Resources/app.asar"),
            Path.home() / "Applications" / "Antigravity.app" / "Contents" / "Resources" / "app.asar",
            Path("/Applications/Utilities/Antigravity.app/Contents/Resources/app.asar"),
        ])
        for bin_name in ["antigravity", "Antigravity"]:
            w = shutil.which(bin_name)
            if w:
                res = _resolve_asar_from_bin(Path(w))
                if res:
                    candidates.append(res)
        # Fallback: Spotlight search
        if not any(p.exists() for p in candidates):
            try:
                out = subprocess.check_output(
                    ["mdfind", "kMDItemFSName == 'Antigravity.app'"],
                    stderr=subprocess.DEVNULL, text=True, timeout=4
                )
                for line in out.splitlines():
                    p = Path(line.strip()) / "Contents" / "Resources" / "app.asar"
                    if p.exists():
                        candidates.append(p)
            except Exception:
                pass
    else:  # Linux
        candidates.extend([
            Path("/opt/Antigravity/resources/app.asar"),
            Path("/opt/antigravity/resources/app.asar"),
            Path("/usr/lib/antigravity/resources/app.asar"),
            Path("/usr/lib64/antigravity/resources/app.asar"),
            Path("/usr/share/antigravity/resources/app.asar"),
            Path("/usr/local/lib/antigravity/resources/app.asar"),
            Path("/usr/local/share/antigravity/resources/app.asar"),
            Path.home() / ".local" / "share" / "Antigravity" / "resources" / "app.asar",
            Path.home() / ".local" / "share" / "antigravity" / "resources" / "app.asar",
            Path.home() / "Applications" / "Antigravity" / "resources" / "app.asar",
            Path.home() / "Antigravity" / "resources" / "app.asar",
            Path("/snap/antigravity/current/resources/app.asar"),
            Path("/var/lib/flatpak/app/com.google.antigravity/current/active/files/extra/antigravity/resources/app.asar"),
            Path.home() / ".local" / "share" / "flatpak" / "app" / "com.google.antigravity" / "current" / "active" / "files" / "extra" / "antigravity" / "resources" / "app.asar",
        ])
        w = shutil.which("antigravity")
        if w:
            res = _resolve_asar_from_bin(Path(w))
            if res:
                candidates.append(res)
        for df in _linux_find_desktop_files():
            entry = _parse_desktop_entry(df)
            exec_cmd = entry.get("Exec", "")
            if exec_cmd and "antigravity_customizer" not in exec_cmd:
                try:
                    parts = shlex.split(exec_cmd)
                    if parts:
                        res = _resolve_asar_from_bin(Path(parts[0]))
                        if res:
                            candidates.append(res)
                except Exception:
                    pass
        # Scan common portable install parent dirs (e.g. ~/Antigravity-x64, ~/Apps/..., ~/Downloads/...)
        search_roots = [
            Path.home(),
            Path.home() / "Apps",
            Path.home() / "Applications",
            Path.home() / "Desktop",
            Path.home() / "Downloads",
            Path.home() / ".local" / "share",
            Path("/opt"),
        ]
        for root in search_roots:
            if not root.exists():
                continue
            try:
                for child in root.iterdir():
                    if child.is_dir() and "antigravity" in child.name.lower():
                        cand1 = child / "resources" / "app.asar"
                        if cand1.exists():
                            candidates.append(cand1)
                        # Depth 2 (e.g. ~/Antigravity-x64/Antigravity-linux-x64/resources/app.asar)
                        try:
                            for sub in child.iterdir():
                                if sub.is_dir():
                                    cand2 = sub / "resources" / "app.asar"
                                    if cand2.exists():
                                        candidates.append(cand2)
                        except Exception:
                            pass
            except Exception:
                pass
        # Check running processes (/proc/*/exe) in case Antigravity is currently open
        if Path("/proc").exists():
            try:
                for proc_exe in Path("/proc").glob("[0-9]*/exe"):
                    try:
                        target = proc_exe.resolve()
                        if "antigravity" in target.name.lower() or "antigravity" in str(target.parent).lower():
                            cand = target.parent / "resources" / "app.asar"
                            if cand.exists():
                                candidates.append(cand)
                    except Exception:
                        pass
            except Exception:
                pass

    for p in candidates:
        if p.exists():
            return p
    return candidates[0] if candidates else Path("app.asar")


def detect_config_path() -> Path:
    """Match Electron's app.getPath('userData') across Windows, macOS, and Linux."""
    system = platform.system()
    if system == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif system == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "Antigravity" / "custom_appearance.json"


def detect_executable(asar_path: Path) -> str | None:
    """Best-effort detection of the Antigravity executable for --restart."""
    system = platform.system()
    if system == "Windows":
        exe = asar_path.parent.parent / "Antigravity.exe"
        return str(exe) if exe.exists() else None
    if system == "Darwin":
        # .../Antigravity.app/Contents/Resources/app.asar -> .../Antigravity.app
        app_bundle = asar_path.parent.parent.parent
        return str(app_bundle) if app_bundle.suffix == ".app" and app_bundle.exists() else "Antigravity"
    # Linux
    app_dir = asar_path.parent.parent
    cands = [
        app_dir / "antigravity",
        app_dir / "Antigravity",
        Path("/usr/bin/antigravity"),
        Path("/opt/Antigravity/antigravity"),
        Path("/usr/lib/antigravity/antigravity"),
    ]
    if app_dir.exists():
        try:
            for item in app_dir.iterdir():
                if item.is_file() and "antigravity" in item.name.lower() and os.access(item, os.X_OK):
                    cands.insert(2, item)
        except Exception:
            pass
    for cand in cands:
        if cand.exists():
            return str(cand)
    return shutil.which("antigravity")


def close_antigravity() -> None:
    system = platform.system()
    if system == "Windows":
        subprocess.run(["taskkill", "/IM", "Antigravity.exe", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif system == "Darwin":
        subprocess.run(["pkill", "-x", "Antigravity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        my_pid = os.getpid()
        killed = False
        if Path("/proc").exists():
            for p_dir in Path("/proc").iterdir():
                if not p_dir.name.isdigit():
                    continue
                pid = int(p_dir.name)
                if pid == my_pid:
                    continue
                try:
                    cmdline = (p_dir / "cmdline").read_bytes().decode("utf-8", errors="ignore").lower()
                    if "antigravity_customizer" in cmdline or "python" in cmdline:
                        continue
                    comm = (p_dir / "comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
                    exe_path = ""
                    try:
                        exe_path = str((p_dir / "exe").resolve()).lower()
                    except Exception:
                        pass
                    if comm == "antigravity" or os.path.basename(exe_path) == "antigravity":
                        os.kill(pid, signal.SIGTERM)
                        killed = True
                except Exception:
                    pass
        if not killed:
            subprocess.run(["pkill", "-x", "antigravity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.0)


def launch_antigravity(asar_path: Path, extra_args: list[str] | None = None) -> None:
    system = platform.system()
    exe = detect_executable(asar_path)
    if not exe:
        print("Could not locate Antigravity executable to relaunch automatically.")
        return
    extra = [a for a in (extra_args or []) if a]
    if system == "Windows":
        # Use explorer.exe so Antigravity launches non-elevated (keeps IME/Unikey working)
        if extra:
            subprocess.Popen([exe, *extra])
        else:
            subprocess.Popen(["explorer.exe", exe])
    elif system == "Darwin":
        cmd = ["open", "-a", exe]
        if extra:
            cmd.extend(["--args", *extra])
        subprocess.Popen(cmd)
    else:
        subprocess.Popen([exe, *extra], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


PRELOAD_HOOK_JS = r"""
/* __AG_TOOLS_PRELOAD_V1__ */
electron_1.contextBridge.exposeInMainWorld('agTools', {
    getConfig: () => electron_1.ipcRenderer.invoke('ag-tools:get-config'),
    saveConfig: (cfg) => electron_1.ipcRenderer.invoke('ag-tools:save-config', cfg),
    pickImage: () => electron_1.ipcRenderer.invoke('ag-tools:pick-image'),
    pickSshKey: () => electron_1.ipcRenderer.invoke('ag-tools:pick-ssh-key'),
    saveSshKey: (hostTarget, keyPath) => electron_1.ipcRenderer.invoke('ag-tools:save-ssh-key', hostTarget, keyPath),
    clearSshSecrets: () => electron_1.ipcRenderer.invoke('ag-tools:clear-ssh-secrets'),
    resetConfig: () => electron_1.ipcRenderer.invoke('ag-tools:reset-config'),
});
"""

WCV_HOOK_JS = r"""
/* __AG_WCV_MULTIPROFILE_V1__ */
function __agResolveMultiProfileRequest(registry, request) {
    try {
        if (!request || !request.tabKey) return request;
        const existing = registry?.entries?.get?.(request.tabKey);
        if (existing && !existing.view?.webContents?.isDestroyed?.()) {
            return { ...request, partition: existing.partition };
        }
        const fs = require('fs');
        const path = require('path');
        const { app } = require('electron');
        const cfgPath = path.join(app.getPath('userData'), 'custom_appearance.json');
        if (!fs.existsSync(cfgPath)) return request;
        const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
        const mode = cfg.browserProfileMode || 'shared';
        if (mode === 'per-tab') {
            const safeKey = String(request.tabKey).replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 64) || 'tab';
            return { ...request, partition: `persist:hub-browser-tab-${safeKey}` };
        }
        if (mode === 'named') {
            const prof = String(cfg.browserActiveProfile || 'Default').trim();
            if (prof && prof !== 'Default') {
                const safeProf = prof.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 48) || 'p1';
                return { ...request, partition: `persist:hub-browser-prof-${safeProf}` };
            }
        }
    } catch (_) {}
    return request;
}
"""

HOOK_JS = r"""
/* __AG_CUSTOM_APPEARANCE_HOOK_V66__ */
const __agWatchedContents = new WeakSet();
const __agLastSentImageByContents = new WeakMap();
const __agActiveHubContents = new Set();
let __agSuppressWatchUntil = 0;

const __AG_THEME_DEFAULTS = {
    enabled: true,
    imagePath: '',
    blur: 0,
    brightness: 1.0,
    overlayAlpha: 0.08,
    panelAlpha: 0.42,
    glassBlur: false,
    size: 'cover',
    position: 'center',
    fontScale: 100,
    customFont: '',
    customMonoFont: '',
    chatWidth: 'default',
    compactSidebar: false,
    accentColor: '',
    hideScrollbars: false,
    windowOpacity: 1.0,
    uiStyle: 'default',
    language: 'vi',
    timeFormat: '24h',
    browserProfileMode: 'shared',
    browserActiveProfile: 'Default',
    browserProfiles: ['Default', 'Admin', 'Teacher', 'Student', 'Guest'],
};

function __agGetConfigPath() {
    const fs = require('fs');
    const path = require('path');
    const os = require('os');
    const { app } = require('electron');
    const primary = path.join(app.getPath('userData'), 'custom_appearance.json');
    const fallback = path.join(os.homedir(), '.antigravity_custom_appearance.json');
    try {
        if (fs.existsSync(primary)) return primary;
        if (fs.existsSync(fallback)) return fallback;
        fs.mkdirSync(path.dirname(primary), { recursive: true });
        fs.accessSync(path.dirname(primary), fs.constants.W_OK);
        return primary;
    } catch (_) {
        return fallback;
    }
}

function __agNormalizeStore(raw) {
    const defaultTheme = { ...__AG_THEME_DEFAULTS, enabled: false, imagePath: '' };
    let themes = (raw && typeof raw.themes === 'object' && raw.themes) ? { ...raw.themes } : null;
    let activeTheme = raw?.activeTheme;

    if (!themes) {
        themes = { Default: defaultTheme };
        if (raw && raw.imagePath) {
            const custom = { ...__AG_THEME_DEFAULTS };
            for (const k of Object.keys(__AG_THEME_DEFAULTS)) {
                if (raw[k] !== undefined) custom[k] = raw[k];
            }
            themes['Custom 1'] = custom;
            activeTheme = 'Custom 1';
        } else {
            activeTheme = 'Default';
        }
    } else {
        themes.Default = defaultTheme;
    }

    if (!activeTheme || !themes[activeTheme]) {
        activeTheme = 'Default';
    }
    const activeData = activeTheme === 'Default'
        ? defaultTheme
        : { ...__AG_THEME_DEFAULTS, ...themes[activeTheme] };

    return {
        ...activeData,
        language: raw?.language || activeData.language || 'vi',
        timeFormat: raw?.timeFormat || activeData.timeFormat || '24h',
        browserProfileMode: raw?.browserProfileMode || activeData.browserProfileMode || 'shared',
        browserActiveProfile: raw?.browserActiveProfile || activeData.browserActiveProfile || 'Default',
        browserProfiles: Array.isArray(raw?.browserProfiles) && raw.browserProfiles.length
            ? raw.browserProfiles
            : ['Default', 'Admin', 'Teacher', 'Student', 'Guest'],
        activeTheme,
        themes,
    };
}

function __agReadConfig() {
    const fs = require('fs');
    const cfgPath = __agGetConfigPath();
    try {
        if (fs.existsSync(cfgPath)) {
            return __agNormalizeStore(JSON.parse(fs.readFileSync(cfgPath, 'utf8')));
        }
    } catch (_) {}
    return __agNormalizeStore(null);
}

function __agWriteConfig(cfg) {
    const fs = require('fs');
    const path = require('path');
    const os = require('os');
    const cfgPath = __agGetConfigPath();
    __agSuppressWatchUntil = Date.now() + 600;
    const payload = JSON.stringify(cfg, null, 2);
    try {
        fs.mkdirSync(path.dirname(cfgPath), { recursive: true });
        fs.writeFileSync(cfgPath, payload, 'utf8');
        return null;
    } catch (err) {
        try {
            const fb = path.join(os.homedir(), '.antigravity_custom_appearance.json');
            fs.writeFileSync(fb, payload, 'utf8');
            return null;
        } catch (err2) {
            return String(err2?.message || err?.message || err);
        }
    }
}

function __agApplyWindowOpacity(opacity) {
    try {
        const { BrowserWindow } = require('electron');
        const op = Math.max(0.5, Math.min(1.0, Number(opacity ?? 1.0)));
        for (const w of BrowserWindow.getAllWindows()) {
            if (!w.isDestroyed?.() && typeof w.setOpacity === 'function') {
                w.setOpacity(op);
            }
        }
    } catch (_) {}
}

function __agPatchMainJsBundle(jsText) {
    try {
        const ktcRe = /for\(let (\w+) of (\w+)\)\{\2=\1\.label\.toLowerCase\(\);let (\w+)=\[\1\.screenLabel\?\?([^,]+),\1\.section,\1\.description,\.\.\.\(\1\.keywords\?\?\[\]\)\]\.join\(" "\)\.toLowerCase\(\),(\w+)=0;for\(let (\w+) of (\w+)\)\{let (\w+)=\2\.startsWith\(\6\)\?4:\2\.includes\(` \$\{\6\}`\)\?3:\2\.includes\(\6\)\?2:\3\.includes\(\6\)\?1:0;if\(\8===0\)\{\5=0;break\}\5\+=\8\}/;
        if (ktcRe.test(jsText)) {
            return jsText.replace(ktcRe, 'for(let $1 of $2){$2=$1.label.toLowerCase();let $3=[$1.screenLabel??$4,$1.section,$1.description,...($1.keywords??[])].join(" ").toLowerCase(),$5=0;for(let $6 of $7){let $8=$2.startsWith($6)?4:$2.includes(` ${$6}`)?3:$2.includes($6)?2:$3.includes($6)?1:(window.__agViSearchMatch?window.__agViSearchMatch($1,$6):0);if($8===0){$5=0;break}$5+=$8}');
        }
    } catch (_) {}
    return jsText;
}

const __agPatchedSessions = new WeakSet();
function __agEnsureSessionMainJsPatch(ses) {
    try {
        if (!ses || __agPatchedSessions.has(ses)) return;
        __agPatchedSessions.add(ses);
        const { net } = require('electron');
        if (!ses.protocol || typeof ses.protocol.handle !== 'function') return;
        ses.protocol.handle('http', async (request) => {
            try {
                const u = new URL(request.url);
                if (request.method === 'GET' && u.pathname === '/main.js' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost')) {
                    const resp = await net.fetch(request, { bypassCustomProtocolHandlers: true });
                    if (resp && resp.ok) {
                        const rawJs = await resp.text();
                        const patchedJs = __agPatchMainJsBundle(rawJs);
                        const headers = new Headers(resp.headers);
                        headers.delete('content-length');
                        headers.delete('content-encoding');
                        return new Response(patchedJs, { status: resp.status, statusText: resp.statusText, headers });
                    }
                    return resp;
                }
            } catch (_) {}
            return net.fetch(request, { bypassCustomProtocolHandlers: true });
        });
    } catch (_) {}
}

function __agSyncGeminiMdLanguage(lang) {
    try {
        const fs = require('fs');
        const path = require('path');
        const os = require('os');
        const geminiDir = path.join(os.homedir(), '.gemini');
        const geminiPath = path.join(geminiDir, 'GEMINI.md');
        const START = '<!-- __AG_CUSTOMIZER_LANG_START__ -->';
        const END = '<!-- __AG_CUSTOMIZER_LANG_END__ -->';
        const block = lang === 'vi'
            ? `${START}\n# Global Rules\n\n- The user's interface language is **Vietnamese (Tiếng Việt)**.\n- Always write your **thinking/reasoning process (suy luận)**, \`toolSummary\`, \`update_focus\`, \`update_steps\`, and user-facing responses in **Vietnamese (Tiếng Việt)** unless the user explicitly asks for another language.\n${END}`
            : `${START}\n# Global Rules\n\n- The user's interface language is **English**.\n- Write your thinking/reasoning process, \`toolSummary\`, \`update_focus\`, \`update_steps\`, and user-facing responses in **English** unless the user explicitly asks for another language.\n${END}`;
        fs.mkdirSync(geminiDir, { recursive: true });
        let content = fs.existsSync(geminiPath) ? fs.readFileSync(geminiPath, 'utf8') : '';
        const startIdx = content.indexOf(START);
        const endIdx = content.indexOf(END);
        if (startIdx !== -1 && endIdx !== -1 && endIdx > startIdx) {
            content = content.slice(0, startIdx) + block + content.slice(endIdx + END.length);
        } else if (content.includes("Always write `toolSummary`, `update_focus`")) {
            content = block + '\n';
        } else {
            content = (content.trimEnd() ? content.trimEnd() + '\n\n' : '') + block + '\n';
        }
        fs.writeFileSync(geminiPath, content, 'utf8');
    } catch (_) {}
}

function __agEnsureIpcRegistered() {
    if (globalThis.__agToolsIpcRegistered) return;
    globalThis.__agToolsIpcRegistered = true;
    try { __agSyncGeminiMdLanguage(__agReadConfig().language || 'en'); } catch (_) {}
    try {
        const { app, session } = require('electron');
        if (process.platform === 'win32' && typeof app.setAppUserModelId === 'function') {
            app.setAppUserModelId('Antigravity.Custom.App');
        }
        if (app.isReady()) {
            __agEnsureSessionMainJsPatch(session?.defaultSession);
        } else {
            app.whenReady().then(() => __agEnsureSessionMainJsPatch(session?.defaultSession)).catch(() => {});
        }
    } catch (_) {}
    try {
        const electronMod = require('electron');
        const { ipcMain, dialog, BrowserWindow } = electronMod;
        if (!globalThis.__agNotifHooked && typeof electronMod.Notification === 'function') {
            globalThis.__agNotifHooked = true;
            try {
                const OrigNotif = electronMod.Notification;
                const trNotifText = (s) => {
                    if (typeof s !== 'string') return s;
                    let m = s.match(/^Agent finished:\s*(.+)$/i);
                    if (m) return 'Tác vụ AI đã xong: ' + m[1];
                    m = s.match(/^(?:Agent needs input|Action required):\s*(.+)$/i);
                    if (m) return 'Tác vụ AI cần bạn xác nhận: ' + m[1];
                    m = s.match(/^Agent error:\s*(.+)$/i);
                    if (m) return 'Tác vụ AI gặp lỗi: ' + m[1];
                    return s;
                };
                class PatchedNotification extends OrigNotif {
                    constructor(opts) {
                        if (opts && typeof opts === 'object' && (__agReadConfig().language || 'vi') === 'vi') {
                            opts = { ...opts };
                            if (opts.title) opts.title = trNotifText(opts.title);
                            if (opts.body) opts.body = trNotifText(opts.body);
                        }
                        super(opts);
                    }
                }
                Object.setPrototypeOf(PatchedNotification, OrigNotif);
                Object.defineProperty(electronMod, 'Notification', { configurable: true, enumerable: true, writable: true, value: PatchedNotification });
            } catch (_) {}
        }
        if (dialog && !globalThis.__agDialogHooked) {
            globalThis.__agDialogHooked = true;
            const nativeDict = {
                'Check for Updates': 'Kiểm tra cập nhật',
                'No updates available': 'Không có bản cập nhật mới',
                'Confirm Quit': 'Xác nhận thoát',
                'Are you sure you want to quit?': 'Bạn có chắc muốn thoát không?',
                'There may be agents or background tasks running.': 'Có thể đang có tác vụ AI hoặc tiến trình nền đang chạy.',
                'Update Available': 'Có bản cập nhật mới',
                'Update Ready': 'Bản cập nhật đã sẵn sàng',
                'Stop SSH server': 'Dừng máy chủ SSH',
                'Stop Server': 'Dừng máy chủ',
                'Agents running on this host will stop and its window will close. The server starts again the next time you connect.': 'Các tác vụ AI đang chạy trên máy chủ này sẽ dừng và cửa sổ sẽ đóng. Máy chủ sẽ tự khởi động lại ở lần kết nối tiếp theo.',
                'Cancel': 'Hủy',
                'Quit': 'Thoát',
                'Restart': 'Khởi động lại',
                'Later': 'Để sau',
                'Download': 'Tải xuống',
                'Yes': 'Có',
                'No': 'Không',
            };
            const trOpt = (s) => {
                if (typeof s !== 'string') return s;
                const t = s.trim();
                if (nativeDict[t]) return nativeDict[t];
                const m = t.match(/^Stop the Antigravity server on (.+)\?$/);
                if (m) return 'Dừng máy chủ Antigravity trên ' + m[1] + '?';
                return s;
            };
            const patchBoxOpts = (opts) => {
                if (!opts || typeof opts !== 'object') return opts;
                if ((__agReadConfig().language || 'en') !== 'vi') return opts;
                const copy = { ...opts };
                if (copy.title) copy.title = trOpt(copy.title);
                if (copy.message) copy.message = trOpt(copy.message);
                if (copy.detail) copy.detail = trOpt(copy.detail);
                if (Array.isArray(copy.buttons)) copy.buttons = copy.buttons.map(trOpt);
                return copy;
            };
            if (typeof dialog.showMessageBox === 'function') {
                const origShowBox = dialog.showMessageBox.bind(dialog);
                dialog.showMessageBox = (...args) => {
                    if (args.length >= 2 && args[1] && typeof args[1] === 'object') args[1] = patchBoxOpts(args[1]);
                    else if (args[0] && typeof args[0] === 'object' && !args[0].webContents) args[0] = patchBoxOpts(args[0]);
                    return origShowBox(...args);
                };
            }
            if (typeof dialog.showMessageBoxSync === 'function') {
                const origShowBoxSync = dialog.showMessageBoxSync.bind(dialog);
                dialog.showMessageBoxSync = (...args) => {
                    if (args.length >= 2 && args[1] && typeof args[1] === 'object') args[1] = patchBoxOpts(args[1]);
                    else if (args[0] && typeof args[0] === 'object' && !args[0].webContents) args[0] = patchBoxOpts(args[0]);
                    return origShowBoxSync(...args);
                };
            }
        }
        ipcMain.handle('ag-tools:get-config', async () => __agReadConfig());
        ipcMain.handle('ag-tools:save-config', async (_evt, nextCfg) => {
            const cur = __agReadConfig();
            const themes = { ...cur.themes };
            let activeTheme = nextCfg?.activeTheme || cur.activeTheme || 'Default';

            if (nextCfg?.__action === 'createTheme' && nextCfg.name) {
                const name = String(nextCfg.name).trim();
                if (name && name !== 'Default') {
                    const base = cur.activeTheme !== 'Default' ? (themes[cur.activeTheme] || __AG_THEME_DEFAULTS) : __AG_THEME_DEFAULTS;
                    themes[name] = { ...__AG_THEME_DEFAULTS, ...base, enabled: true };
                    activeTheme = name;
                }
            } else if (nextCfg?.__action === 'renameTheme' && nextCfg.oldName && nextCfg.newName) {
                const oldN = String(nextCfg.oldName).trim();
                const newN = String(nextCfg.newName).trim();
                if (oldN !== 'Default' && newN && newN !== 'Default' && themes[oldN] && !themes[newN]) {
                    themes[newN] = themes[oldN];
                    delete themes[oldN];
                    if (activeTheme === oldN) activeTheme = newN;
                }
            } else if (nextCfg?.__action === 'deleteTheme' && nextCfg.name) {
                const delN = String(nextCfg.name).trim();
                if (delN !== 'Default' && themes[delN]) {
                    delete themes[delN];
                    if (activeTheme === delN) activeTheme = 'Default';
                }
            } else if (nextCfg?.__action === 'selectTheme' && nextCfg.name) {
                if (themes[nextCfg.name]) {
                    activeTheme = nextCfg.name;
                }
            } else if (activeTheme !== 'Default') {
                const updatedTheme = { ...__AG_THEME_DEFAULTS, ...(themes[activeTheme] || {}) };
                for (const k of Object.keys(__AG_THEME_DEFAULTS)) {
                    if (nextCfg[k] !== undefined) updatedTheme[k] = nextCfg[k];
                }
                themes[activeTheme] = updatedTheme;
            }

            const normalized = __agNormalizeStore({
                activeTheme,
                themes,
                language: nextCfg?.language !== undefined ? nextCfg.language : cur.language,
                timeFormat: nextCfg?.timeFormat !== undefined ? nextCfg.timeFormat : cur.timeFormat,
                browserProfileMode: nextCfg?.browserProfileMode !== undefined ? nextCfg.browserProfileMode : cur.browserProfileMode,
                browserActiveProfile: nextCfg?.browserActiveProfile !== undefined ? nextCfg.browserActiveProfile : cur.browserActiveProfile,
                browserProfiles: Array.isArray(nextCfg?.browserProfiles) ? nextCfg.browserProfiles : cur.browserProfiles,
            });
            const writeErr = __agWriteConfig(normalized);
            __agSyncGeminiMdLanguage(normalized.language || 'vi');
            __agApplyWindowOpacity(normalized.windowOpacity);
            const imgChanged = (normalized.imagePath || '') !== (cur.imagePath || '') || normalized.enabled !== cur.enabled || Boolean(nextCfg?.__action);
            for (const wc of __agActiveHubContents) {
                if (!wc.isDestroyed?.()) __agApplyCustomAppearance(wc, imgChanged);
            }
            if (_evt?.sender && !__agActiveHubContents.has(_evt.sender)) {
                __agApplyCustomAppearance(_evt.sender, imgChanged);
            }
            return writeErr ? { ...normalized, __saveError: writeErr } : normalized;
        });
        ipcMain.handle('ag-tools:reset-config', async (_evt) => {
            const cur = __agReadConfig();
            const normalized = __agNormalizeStore({ activeTheme: 'Default', themes: cur.themes });
            __agWriteConfig(normalized);
            __agSyncGeminiMdLanguage(normalized.language || 'en');
            __agApplyWindowOpacity(1.0);
            for (const wc of __agActiveHubContents) {
                if (!wc.isDestroyed?.()) __agApplyCustomAppearance(wc, true);
            }
            if (_evt?.sender && !__agActiveHubContents.has(_evt.sender)) {
                __agApplyCustomAppearance(_evt.sender, true);
            }
            return normalized;
        });
        ipcMain.handle('ag-tools:pick-image', async (evt) => {
            const path = require('path');
            const os = require('os');
            const win = BrowserWindow.fromWebContents(evt.sender) || BrowserWindow.getFocusedWindow();
            const res = await dialog.showOpenDialog(win, {
                title: 'Select Background Image',
                defaultPath: path.join(os.homedir(), 'Pictures'),
                properties: ['openFile'],
                filters: [
                    { name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'] },
                    { name: 'All Files', extensions: ['*'] },
                ],
            });
            if (res.canceled || !res.filePaths?.length) return null;
            return res.filePaths[0];
        });
        ipcMain.handle('ag-tools:pick-ssh-key', async (evt) => {
            const path = require('path');
            const os = require('os');
            const win = BrowserWindow.fromWebContents(evt.sender) || BrowserWindow.getFocusedWindow();
            const res = await dialog.showOpenDialog(win, {
                title: 'Select SSH Private Key',
                defaultPath: path.join(os.homedir(), '.ssh'),
                properties: ['openFile', 'showHiddenFiles'],
                filters: [
                    { name: 'SSH Keys', extensions: ['pem', 'key', 'ppk', '*'] },
                ],
            });
            if (res.canceled || !res.filePaths?.length) return null;
            return res.filePaths[0];
        });
        ipcMain.handle('ag-tools:save-ssh-key', async (_evt, hostTarget, keyPath) => {
            const fs = require('fs');
            const path = require('path');
            const os = require('os');
            const cleanKey = String(keyPath || '').trim();
            if (!cleanKey) return false;
            const rawHost = String(hostTarget || '').trim();
            const atIdx = rawHost.lastIndexOf('@');
            let hostPart = atIdx >= 0 ? rawHost.slice(atIdx + 1) : rawHost;
            if (hostPart.includes(':') && !hostPart.startsWith('[')) hostPart = hostPart.split(':')[0];
            const hostPattern = hostPart || '*';
            const sshDir = path.join(os.homedir(), '.ssh');
            const cfgPath = path.join(sshDir, 'config');
            fs.mkdirSync(sshDir, { recursive: true });
            let content = fs.existsSync(cfgPath) ? fs.readFileSync(cfgPath, 'utf8') : '';
            const safeKey = cleanKey.includes(' ') ? `"${cleanKey}"` : cleanKey;
            const hostBlockRe = new RegExp(`(^|\\r?\\n)Host\\s+${hostPattern.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&')}(?:\\r?\\n[ \\t]+[^\\r\\n]*)*`, 'm');
            const newBlock = `\nHost ${hostPattern}\n  IdentityFile ${safeKey}\n  IdentitiesOnly yes\n`;
            if (hostBlockRe.test(content)) {
                content = content.replace(hostBlockRe, (m) => {
                    if (/IdentityFile/i.test(m)) {
                        return m.replace(/(^[ \\t]*IdentityFile[ \\t]+).*$/im, `$1${safeKey}`);
                    }
                    return m + `\n  IdentityFile ${safeKey}\n  IdentitiesOnly yes`;
                });
            } else {
                content = (content.trimEnd() ? content.trimEnd() + '\n' : '') + newBlock;
            }
            fs.writeFileSync(cfgPath, content, 'utf8');
            return true;
        });
        ipcMain.handle('ag-tools:clear-ssh-secrets', async () => {
            try {
                const fs = require('fs');
                const path = require('path');
                const { app } = require('electron');
                const p = path.join(app.getPath('userData'), 'ssh_secrets.json');
                if (fs.existsSync(p)) fs.unlinkSync(p);
                return true;
            } catch (_) { return false; }
        });
    } catch (_) {}
}

function __agApplyCustomAppearance(hubContents, forceImage = false) {
    try {
        __agEnsureIpcRegistered();
        if (!hubContents || hubContents.isDestroyed?.()) return;
        if (forceImage) __agLastSentImageByContents.delete(hubContents);
        const fs = require('fs');
        const path = require('path');
        const cfgPath = __agGetConfigPath();

        if (!__agWatchedContents.has(hubContents)) {
            __agWatchedContents.add(hubContents);
            __agActiveHubContents.add(hubContents);
            let debounceTimer = null;
            const dirPath = path.dirname(cfgPath);
            try {
                fs.mkdirSync(dirPath, { recursive: true });
                const watcher = fs.watch(dirPath, (_evt, filename) => {
                    if (Date.now() < __agSuppressWatchUntil) return;
                    if (!filename || filename === 'custom_appearance.json') {
                        clearTimeout(debounceTimer);
                        debounceTimer = setTimeout(() => __agApplyCustomAppearance(hubContents), 150);
                    }
                });
                hubContents.once('destroyed', () => {
                    __agActiveHubContents.delete(hubContents);
                    clearTimeout(debounceTimer);
                    try { watcher.close(); } catch (_) {}
                });
            } catch (_) {}
        }

        const cfg = __agReadConfig();
        __agApplyWindowOpacity(cfg.windowOpacity);

        let dataUri = '';
        let sendDataUri = false;
        if (cfg.enabled !== false && cfg.imagePath && fs.existsSync(cfg.imagePath)) {
            const imgKey = cfg.imagePath + ':' + fs.statSync(cfg.imagePath).mtimeMs;
            if (__agLastSentImageByContents.get(hubContents) !== imgKey) {
                const ext = path.extname(cfg.imagePath).toLowerCase();
                const mimeMap = {
                    '.png': 'image/png',
                    '.jpg': 'image/jpeg',
                    '.jpeg': 'image/jpeg',
                    '.webp': 'image/webp',
                    '.gif': 'image/gif',
                    '.bmp': 'image/bmp',
                    '.svg': 'image/svg+xml',
                };
                const mime = mimeMap[ext] || 'image/png';
                const b64 = fs.readFileSync(cfg.imagePath).toString('base64');
                dataUri = `data:${mime};base64,${b64}`;
                __agLastSentImageByContents.set(hubContents, imgKey);
                sendDataUri = true;
            }
        } else {
            __agLastSentImageByContents.delete(hubContents);
        }

        const payload = JSON.stringify({
            ...cfg,
            dataUri: sendDataUri ? dataUri : undefined,
        });

        const applyJs = `(() => {
            const cfg = ${payload};
            if (cfg.dataUri) {
                window.__agCachedDataUri = cfg.dataUri;
            } else if (cfg.enabled === false || !cfg.imagePath) {
                window.__agCachedDataUri = '';
            }
            const activeDataUri = window.__agCachedDataUri || '';
            const hasWallpaper = Boolean(cfg.enabled !== false && activeDataUri);

            // 1. Wallpaper layer
            let layer = document.getElementById('ag-custom-bg-layer');
            if (!hasWallpaper) {
                layer?.remove();
            } else {
                if (!layer) {
                    layer = document.createElement('div');
                    layer.id = 'ag-custom-bg-layer';
                    layer.innerHTML = '<div id="ag-custom-bg-overlay"></div>';
                    document.documentElement.insertBefore(layer, document.documentElement.firstChild);
                }
                Object.assign(layer.style, {
                    position: 'fixed',
                    inset: '0',
                    zIndex: '0',
                    pointerEvents: 'none',
                    backgroundImage: 'url("' + activeDataUri + '")',
                    backgroundSize: cfg.size || 'cover',
                    backgroundPosition: cfg.position || 'center',
                    backgroundRepeat: 'no-repeat',
                    filter: 'blur(' + Number(cfg.blur || 0) + 'px) brightness(' + Number(cfg.brightness || 1) + ')',
                    transform: Number(cfg.blur || 0) > 0 ? 'scale(1.03)' : 'none',
                });
                const overlay = document.getElementById('ag-custom-bg-overlay');
                if (overlay) {
                    Object.assign(overlay.style, {
                        position: 'absolute',
                        inset: '0',
                        backgroundColor: 'rgba(12, 14, 20, ' + Number(cfg.overlayAlpha ?? 0.08) + ')',
                        pointerEvents: 'none',
                    });
                }
            }

            // 2. Global style tweaks
            let style = document.getElementById('ag-custom-bg-style');
            if (!style) {
                style = document.createElement('style');
                style.id = 'ag-custom-bg-style';
                document.head.appendChild(style);
            }
            let css = '';
            if (hasWallpaper) {
                css += \`
                    html, body, #root, #app, #root > div, #app > div {
                        background: transparent !important;
                        background-color: transparent !important;
                    }
                    body { position: relative !important; z-index: 1 !important; }
                \`;
                if (cfg.glassBlur) {
                    css += \`[data-ag-rgb] { backdrop-filter: blur(8px) !important; -webkit-backdrop-filter: blur(8px) !important; }\`;
                }
            }
            if (cfg.fontScale && Number(cfg.fontScale) !== 100) {
                css += \`html { font-size: \${Number(cfg.fontScale)}% !important; }\`;
            }
            if (cfg.customFont && cfg.customFont.trim()) {
                const f = cfg.customFont.trim().replace(/["'<>]/g, '');
                css += \`body, button, input, textarea, select { font-family: "\${f}", system-ui, sans-serif !important; }\`;
            }
            if (cfg.customMonoFont && cfg.customMonoFont.trim()) {
                const mf = cfg.customMonoFont.trim().replace(/["'<>]/g, '');
                css += \`:root { --font-mono: "\${mf}", ui-monospace, monospace !important; } code, pre, kbd, samp, tt, .font-mono, [class*="mono"], .monaco-editor, .monaco-editor * { font-family: "\${mf}", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace !important; }\`;
            }
            if (cfg.chatWidth === 'wide') {
                css += \`[class*="max-w-3xl"], [class*="max-w-2xl"] { max-width: 960px !important; }\`;
            } else if (cfg.chatWidth === 'full') {
                css += \`[class*="max-w-3xl"], [class*="max-w-2xl"], [class*="max-w-4xl"] { max-width: 96% !important; }\`;
            }
            if (cfg.compactSidebar) {
                css += \`aside a, aside button, nav a, nav button { padding-top: 4px !important; padding-bottom: 4px !important; min-height: 28px !important; }\`;
            }
            if (cfg.hideScrollbars) {
                css += \`::-webkit-scrollbar { width: 0px !important; height: 0px !important; }\`;
            }
            if (cfg.accentColor && /^#[0-9a-fA-F]{6}$/.test(cfg.accentColor.trim())) {
                const ac = cfg.accentColor.trim();
                css += \`:root { --primary: \${ac} !important; --accent: \${ac} !important; accent-color: \${ac} !important; }\`;
            }

            css += \`
                .ag-wui-dd { position: relative; min-width: 140px; user-select: none; }
                .ag-wui-dd-btn {
                    display: flex; align-items: center; justify-content: space-between; gap: 10px;
                    width: 100%; padding: 6px 12px; border-radius: 6px; font-size: 13px; cursor: pointer;
                    border: 1px solid rgba(128,128,128,0.28); border-bottom-width: 2px;
                    background: rgba(128,128,128,0.10); color: inherit;
                    transition: background 0.15s, border-color 0.15s, transform 0.1s;
                }
                .ag-wui-dd-btn:hover { background: rgba(128,128,128,0.18); border-color: rgba(128,128,128,0.45); }
                .ag-wui-dd-btn:active { transform: scale(0.985); }
                .ag-wui-dd-arrow { transition: transform 0.2s cubic-bezier(0.2,0.8,0.2,1); opacity: 0.75; flex-shrink: 0; }
                .ag-wui-dd.open .ag-wui-dd-arrow { transform: rotate(180deg); }
                .ag-wui-dd-menu {
                    position: absolute; top: calc(100% + 4px); left: 0; right: 0; z-index: 99999;
                    border-radius: 8px; padding: 4px; max-height: 240px; overflow-y: auto; display: none;
                    background: rgba(252, 252, 254, 0.96); color: #1d1d1f;
                    border: 1px solid rgba(0,0,0,0.10);
                    box-shadow: 0 10px 28px rgba(0,0,0,0.18);
                    animation: agWinuiPop 0.16s cubic-bezier(0.2,0.8,0.2,1);
                }
                .dark .ag-wui-dd-menu, [data-theme="dark"] .ag-wui-dd-menu {
                    background: rgba(32, 34, 42, 0.96); color: #f4f4f5;
                    border: 1px solid rgba(255,255,255,0.14);
                    box-shadow: 0 10px 28px rgba(0,0,0,0.42);
                }
                .ag-wui-dd.open .ag-wui-dd-menu { display: block; }
                .ag-wui-dd-opt {
                    position: relative; padding: 7px 10px 7px 14px; border-radius: 5px; font-size: 13px;
                    cursor: pointer; display: flex; align-items: center; transition: background 0.12s;
                }
                .ag-wui-dd-opt:hover { background: rgba(0, 95, 186, 0.08); }
                .dark .ag-wui-dd-opt:hover, [data-theme="dark"] .ag-wui-dd-opt:hover { background: rgba(255,255,255,0.10); }
                .ag-wui-dd-opt.selected { background: rgba(0, 95, 186, 0.12); font-weight: 600; }
                .dark .ag-wui-dd-opt.selected, [data-theme="dark"] .ag-wui-dd-opt.selected { background: rgba(96, 165, 250, 0.18); }
                .ag-wui-dd-opt.selected::before {
                    content: ''; position: absolute; left: 4px; top: 7px; bottom: 7px; width: 3px;
                    border-radius: 3px; background: #005fba;
                }
                .dark .ag-wui-dd-opt.selected::before, [data-theme="dark"] .ag-wui-dd-opt.selected::before {
                    background: #60a5fa;
                }
                @keyframes agWinuiPop {
                    from { opacity: 0; transform: translateY(-6px) scale(0.98); }
                    to { opacity: 1; transform: translateY(0) scale(1); }
                }
                @keyframes agPageWinIn {
                    from { opacity: 0; transform: translateY(8px) scale(0.998); filter: blur(2px); }
                    to { opacity: 1; transform: translateY(0) scale(1); filter: blur(0); }
                }
                .ag-wui-switch {
                    position: relative; display: inline-flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;
                }
                .ag-wui-switch input[type="checkbox"] {
                    appearance: none; -webkit-appearance: none;
                    width: 40px; height: 20px; border-radius: 999px !important;
                    border: 1.5px solid rgba(128,128,128,0.55) !important;
                    background: rgba(128,128,128,0.12) !important;
                    position: relative; cursor: pointer; outline: none; flex-shrink: 0;
                    transition: background 0.2s ease, border-color 0.2s ease !important;
                }
                .ag-wui-switch input[type="checkbox"]::after {
                    content: ''; position: absolute; top: 2.5px; left: 3px;
                    width: 12px; height: 12px; border-radius: 50%;
                    background: rgba(128,128,128,0.85);
                    transition: transform 0.22s cubic-bezier(0.25, 1, 0.5, 1), background 0.2s ease, width 0.15s ease;
                }
                .ag-wui-switch input[type="checkbox"]:hover::after { width: 14px; }
                .ag-wui-switch input[type="checkbox"]:checked {
                    background: #005fba !important; border-color: #005fba !important;
                }
                .dark .ag-wui-switch input[type="checkbox"]:checked, [data-theme="dark"] .ag-wui-switch input[type="checkbox"]:checked {
                    background: #60a5fa !important; border-color: #60a5fa !important;
                }
                .ag-wui-switch input[type="checkbox"]:checked::after {
                    transform: translateX(19px); background: #ffffff;
                }
                .dark .ag-wui-switch input[type="checkbox"]:checked::after, [data-theme="dark"] .ag-wui-switch input[type="checkbox"]:checked::after {
                    background: #0f172a;
                }
                .ag-sidebar-slider {
                    position: fixed; width: 3.5px; border-radius: 4px;
                    background: var(--ag-winui-accent, #60a5fa);
                    pointer-events: none; z-index: 99998; opacity: 0;
                    transition: transform 0.25s cubic-bezier(0.25, 1, 0.5, 1), height 0.2s ease, left 0.2s ease, opacity 0.15s ease;
                    box-shadow: 0 0 8px rgba(96, 165, 250, 0.45);
                }
                #ag-yt-progress {
                    position: fixed; top: 0; left: 0; height: 2.5px; width: 0%; z-index: 999999;
                    background: linear-gradient(90deg, var(--ag-winui-accent, #60a5fa), #38bdf8);
                    pointer-events: none; opacity: 0;
                    transition: width 0.22s cubic-bezier(0.2, 0.8, 0.2, 1), opacity 0.2s ease;
                }
                .ag-page-win-in {
                    animation: agPageWinIn 220ms cubic-bezier(.2,.8,.2,1) forwards !important;
                }
                [data-ag-left-prefix="1"]::before {
                    content: "Còn lại ";
                }
            \`;

            if (cfg.uiStyle === 'winui3') {
                const isDarkUi = document.documentElement.classList.contains('dark') ||
                                 document.documentElement.getAttribute('data-theme') === 'dark' ||
                                 (getComputedStyle(document.body).color.match(/\\d+/g)?.[0] > 150);
                const winAccent = (cfg.accentColor && /^#[0-9a-fA-F]{6}$/.test(cfg.accentColor.trim()))
                    ? cfg.accentColor.trim()
                    : (isDarkUi ? '#60a5fa' : '#005fba');
                const borderColW = isDarkUi ? 'rgba(255,255,255,0.12)' : 'rgba(0,0,0,0.09)';
                const ctrlBgW = isDarkUi ? 'rgba(255,255,255,0.06)' : 'rgba(255,255,255,0.72)';
                const ctrlHoverW = isDarkUi ? 'rgba(255,255,255,0.11)' : 'rgba(0,95,186,0.07)';
                const micaBgW = isDarkUi ? 'rgba(24,26,32,0.88)' : 'rgba(248,249,252,0.92)';

                css += \`
                    :root { --ag-winui-accent: \${winAccent}; accent-color: \${winAccent} !important; }
                    aside, [data-testid*="sidebar"] {
                        margin: 6px 0 6px 6px !important;
                        border-radius: 12px !important;
                        border: 1px solid \${borderColW} !important;
                        box-shadow: 0 4px 18px rgba(0,0,0,0.08) !important;
                    }
                    aside button, aside a, nav button, nav a {
                        position: relative !important;
                        border-radius: 6px !important;
                        transition: background-color 0.15s ease, transform 0.1s ease, color 0.15s ease !important;
                    }
                    aside button:hover, aside a:hover, nav button:hover, nav a:hover {
                        background-color: \${ctrlHoverW} !important;
                    }
                    button:not(.ag-wui-dd-btn):not([data-ag-tools-tab]), [role="button"] {
                        border-radius: 7px !important;
                        transition: background-color 0.15s ease, transform 0.1s ease, box-shadow 0.15s ease, border-color 0.15s ease !important;
                    }
                    #ag-tools-panel button:not(.ag-wui-dd-btn),
                    [role="dialog"] button:not([role="tab"]):not(.ag-wui-dd-btn) {
                        border: 1px solid \${borderColW} !important;
                        border-bottom: 1.5px solid \${isDarkUi ? 'rgba(255,255,255,0.20)' : 'rgba(0,0,0,0.18)'} !important;
                        background-color: \${ctrlBgW} !important;
                        box-shadow: 0 1px 2px rgba(0,0,0,0.05) !important;
                    }
                    #ag-tools-panel button:not(.ag-wui-dd-btn):hover,
                    [role="dialog"] button:not([role="tab"]):not(.ag-wui-dd-btn):hover {
                        background-color: \${ctrlHoverW} !important;
                        border-color: \${winAccent} !important;
                    }
                    button:active, [role="button"]:active {
                        transform: scale(0.97) !important;
                    }
                    input:not([type="checkbox"]):not([type="radio"]):not([type="range"]), textarea, select {
                        border-radius: 7px !important;
                        border: 1px solid \${borderColW} !important;
                        border-bottom: 2px solid \${isDarkUi ? 'rgba(255,255,255,0.28)' : 'rgba(0,0,0,0.25)'} !important;
                        background-color: \${ctrlBgW} !important;
                        transition: border-color 0.15s ease, box-shadow 0.15s ease !important;
                    }
                    input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):focus, textarea:focus, select:focus {
                        border-bottom-color: \${winAccent} !important;
                        box-shadow: 0 0 0 2px \${isDarkUi ? 'rgba(96,165,250,0.18)' : 'rgba(0,95,186,0.14)'} !important;
                        outline: none !important;
                    }
                    [role="dialog"], [role="menu"], [role="listbox"] {
                        border-radius: 14px !important;
                        border: 1px solid \${borderColW} !important;
                        background-color: \${micaBgW} !important;
                        box-shadow: 0 22px 54px rgba(0,0,0,0.32) !important;
                        animation: agWinuiPop 0.2s cubic-bezier(0.2, 0.8, 0.2, 1) !important;
                    }
                    ::-webkit-scrollbar { width: 6px !important; height: 6px !important; }
                    ::-webkit-scrollbar-thumb { border-radius: 999px !important; background: rgba(128,128,128,0.42) !important; }
                    ::-webkit-scrollbar-thumb:hover { background: \${winAccent} !important; }
                \`;
            }
            style.textContent = css;

            // 3. Theme-aware panel transparency
            const getThemeKey = () =>
                (document.documentElement.className || '') + '|' +
                (document.documentElement.getAttribute('data-theme') || '') + '|' +
                (document.body?.className || '');

            const clearCachedPanels = () => {
                document.querySelectorAll('[data-ag-rgb]').forEach(el => {
                    if (el.dataset.agOrigBg) {
                        el.style.backgroundColor = el.dataset.agOrigBg;
                    } else {
                        el.style.removeProperty('background-color');
                    }
                    delete el.dataset.agRgb;
                    delete el.dataset.agOrigBg;
                });
            };

            const isOpaqueBg = (bg) => {
                if (!bg || bg === 'transparent' || bg === 'none') return false;
                const alphaMatch = bg.match(/[,\\/]\\s*([\\d.]+)\\s*\\)$/);
                if (alphaMatch && parseFloat(alphaMatch[1]) <= 0.82) return false;
                return true;
            };

            const patchPanels = () => {
                if (!hasWallpaper) {
                    clearCachedPanels();
                    return;
                }
                const curTheme = getThemeKey();
                if (window.__agLastThemeKey && window.__agLastThemeKey !== curTheme) {
                    clearCachedPanels();
                }
                window.__agLastThemeKey = curTheme;

                const pct = Math.round(Number(cfg.panelAlpha ?? 0.42) * 100);
                const els = document.querySelectorAll('div, main, aside, section, header, nav');
                for (const el of els) {
                    if (el.id === 'ag-custom-bg-layer' || el.id === 'ag-custom-bg-overlay' || el.closest('#ag-tools-panel')) continue;
                    if (el.closest('[role="dialog"], [role="menu"], [role="listbox"], pre, code')) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width < 200 || rect.height < 120) continue;

                    if (el.dataset.agRgb) {
                        el.style.setProperty('background-color', 'color-mix(in srgb, ' + el.dataset.agRgb + ' ' + pct + '%, transparent)', 'important');
                        continue;
                    }
                    const bg = getComputedStyle(el).backgroundColor;
                    if (isOpaqueBg(bg)) {
                        el.dataset.agOrigBg = el.style.backgroundColor || '';
                        el.dataset.agRgb = bg;
                        el.style.setProperty('background-color', 'color-mix(in srgb, ' + bg + ' ' + pct + '%, transparent)', 'important');
                    }
                }
            };

            // 4. Inject "Antigravity Tools by TruongHieu" tab into Antigravity Settings
            const renderToolsPanel = (container, stateCfg) => {
                container.innerHTML = '';
                const wrap = document.createElement('div');
                wrap.id = 'ag-tools-panel';
                wrap.style.cssText = 'padding: 20px 24px; max-width: 720px; font-size: 13px; color: inherit; overflow-y: auto; max-height: 100%;';

                const isDark = getComputedStyle(document.body).color.match(/\\d+/g)?.[0] > 150;
                const cardBg = isDark ? 'rgba(255,255,255,0.05)' : 'rgba(0,0,0,0.04)';
                const borderCol = isDark ? 'rgba(255,255,255,0.12)' : 'rgba(0,0,0,0.12)';
                const inputBg = isDark ? 'rgba(0,0,0,0.35)' : 'rgba(255,255,255,0.85)';

                const isDefaultTheme = (stateCfg.activeTheme || 'Default') === 'Default';
                const themeNames = Object.keys(stateCfg.themes || { Default: {} });
                const isVi = (stateCfg.language || 'en') === 'vi';
                const T = isVi ? {
                    sub: 'Tùy chỉnh trực tiếp — áp dụng ngay không cần khởi động lại',
                    resetBtn: 'Về Mặc Định',
                    langLabel: 'Ngôn ngữ:',
                    timeLabel: 'Định dạng giờ:',
                    themeLabel: 'Giao diện:',
                    uiLabel: 'Kiểu UI:',
                    uiHint: 'WinUI3 bật nút bấm Fluent, thanh gạt mượt & hiệu ứng',
                    newBtn: '+ Tạo mới', renBtn: 'Đổi tên', delBtn: 'Xóa',
                    saveBtn: 'Lưu', cancelBtn: 'Hủy',
                    defNotice: 'Đang dùng <b>Default</b> (giao diện gốc). Bấm <b>+ Tạo mới</b> để tùy chỉnh.',
                    pClear: 'Mẫu: Ảnh Nét', pGlass: 'Mẫu: Kính Mờ', pFocus: 'Mẫu: Tập Trung',
                    wallTitle: 'Hình nền & Nền', enabled: 'Bật',
                    chooseImg: 'Chọn ảnh...', clearBg: 'Xóa nền',
                    blur: 'Độ mờ (Blur):', bright: 'Độ sáng:',
                    overlay: 'Độ tối lớp phủ:', panelOp: 'Độ đục Panel:',
                    fit: 'Vừa khung:', glassBlur: 'Kính mờ (Glass)', winOp: 'Độ trong suốt cửa sổ:',
                    typoTitle: 'Chữ, Bố cục & Tinh chỉnh',
                    fscale: 'Cỡ chữ:', chatW: 'Độ rộng khung chat:',
                    uiFont: 'Font giao diện:', monoFont: 'Font code (Monospace):',
                    accent: 'Màu nhấn (#hex):', compact: 'Thu gọn thanh bên', hideScroll: 'Ẩn thanh cuộn',
                    mpTitle: 'Trình duyệt đa nhân cách (Multi-Profile)',
                    mpDesc: 'Tách cookie & phiên đăng nhập theo từng tab hoặc theo profile để test nhiều tài khoản cùng lúc. Tab đã mở giữ nguyên phiên cũ.',
                    mpMode: 'Chế độ Profile:', mpActive: 'Profile đang chọn:', mpAdd: '+ Thêm Profile',
                } : {
                    sub: 'Live customization — changes apply immediately without restart',
                    resetBtn: 'Switch to Default',
                    langLabel: 'Language:',
                    timeLabel: 'Time Format:',
                    themeLabel: 'Custom Theme:',
                    uiLabel: 'Custom UI:',
                    uiHint: 'WinUI3 applies Fluent controls, gliding slider & animations',
                    newBtn: '+ Custom', renBtn: 'Rename', delBtn: 'Delete',
                    saveBtn: 'Save', cancelBtn: 'Cancel',
                    defNotice: 'Using <b>Default</b> (original Antigravity). Click <b>+ Custom</b> to create your own theme.',
                    pClear: 'Preset: Clear Wallpaper', pGlass: 'Preset: Frosted Glass', pFocus: 'Preset: Focus Dim',
                    wallTitle: 'Wallpaper & Background', enabled: 'Enabled',
                    chooseImg: 'Choose Image...', clearBg: 'Clear BG',
                    blur: 'Blur:', bright: 'Brightness:',
                    overlay: 'Overlay Darkness:', panelOp: 'Panel Opacity:',
                    fit: 'Fit:', glassBlur: 'Frosted Glass Blur', winOp: 'Window Opacity:',
                    typoTitle: 'Typography, Layout & Tweaks',
                    fscale: 'Font Scale:', chatW: 'Chat Width:',
                    uiFont: 'Custom UI Font:', monoFont: 'Monospace Font (Code):',
                    accent: 'Accent Color (#hex):', compact: 'Compact Sidebar', hideScroll: 'Hide Scrollbars',
                    mpTitle: 'Multi-Profile Browser',
                    mpDesc: 'Isolate cookies & sessions per tab or by named profile for multi-account testing. Already-open tabs keep their session.',
                    mpMode: 'Profile Mode:', mpActive: 'Active Profile (for Named mode):', mpAdd: '+ Add Profile',
                };

                wrap.innerHTML = \`
                    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px;">
                        <div>
                            <h2 style="margin:0;font-size:18px;font-weight:700;">Antigravity Tools by TruongHieu</h2>
                            <div style="opacity:0.7;font-size:12px;margin-top:2px;">\${T.sub}</div>
                        </div>
                        <button id="agt-reset" style="padding:6px 12px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.resetBtn}</button>
                    </div>

                    <div style="background:\${cardBg};border:1px solid \${borderCol};border-radius:10px;padding:12px 14px;margin-bottom:12px;">
                        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
                            <span style="font-weight:600;min-width:105px;">\${T.langLabel}</span>
                            <div id="agt-lang-dd" style="flex:1;min-width:130px;max-width:190px;"></div>
                            <span style="font-weight:600;margin-left:8px;">\${T.timeLabel}</span>
                            <div id="agt-timefmt-dd" style="flex:1;min-width:120px;max-width:170px;"></div>
                        </div>
                        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                            <span style="font-weight:600;min-width:105px;">\${T.themeLabel}</span>
                            <div id="agt-theme-dd" style="flex:1;min-width:150px;"></div>
                            <button id="agt-new-theme" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.newBtn}</button>
                            \${!isDefaultTheme ? \`
                                <button id="agt-ren-theme" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.renBtn}</button>
                                <button id="agt-del-theme" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:#f87171;cursor:pointer;">\${T.delBtn}</button>
                            \` : ''}
                        </div>
                        <div style="display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap;">
                            <span style="font-weight:600;min-width:105px;">\${T.uiLabel}</span>
                            <div id="agt-uistyle-dd" style="flex:1;min-width:150px;max-width:240px;"></div>
                            <span style="font-size:12px;opacity:0.65;">\${T.uiHint}</span>
                        </div>
                        <div id="agt-theme-prompt" style="display:none;margin-top:10px;gap:8px;align-items:center;">
                            <input id="agt-theme-name-in" type="text" placeholder="Enter theme name..." style="flex:1;padding:5px 8px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            <button id="agt-theme-confirm" style="padding:5px 12px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.saveBtn}</button>
                            <button id="agt-theme-cancel" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.cancelBtn}</button>
                        </div>
                        \${isDefaultTheme ? \`<div style="margin-top:8px;font-size:12px;opacity:0.75;">\${T.defNotice}</div>\` : ''}
                    </div>

                    <div id="agt-editor-fields" style="\${isDefaultTheme ? 'opacity:0.45;pointer-events:none;' : ''}">
                    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;">
                        <button class="agt-preset" data-preset="clear" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.pClear}</button>
                        <button class="agt-preset" data-preset="glass" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.pGlass}</button>
                        <button class="agt-preset" data-preset="focus" style="padding:5px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.pFocus}</button>
                    </div>

                    <div style="background:\${cardBg};border:1px solid \${borderCol};border-radius:10px;padding:14px;margin-bottom:12px;">
                        <div style="font-weight:600;margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;">
                            <span>\${T.wallTitle}</span>
                            <label class="ag-wui-switch" style="font-weight:400;">
                                <input type="checkbox" id="agt-enabled" \${stateCfg.enabled !== false ? 'checked' : ''} /> <span>\${T.enabled}</span>
                            </label>
                        </div>
                        <div style="display:flex;gap:8px;margin-bottom:10px;">
                            <input id="agt-img" type="text" value="\${(stateCfg.imagePath || '').replace(/"/g, '&quot;')}" placeholder="Path to image..." style="flex:1;padding:6px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            <button id="agt-browse" style="padding:6px 12px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.chooseImg}</button>
                            <button id="agt-clear-bg" style="padding:6px 10px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:#f87171;cursor:pointer;">\${T.clearBg}</button>
                        </div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px 16px;">
                            <label>\${T.blur} <span id="agt-blur-v">\${stateCfg.blur ?? 0}</span>px
                                <input id="agt-blur" type="range" min="0" max="20" step="0.5" value="\${stateCfg.blur ?? 0}" style="width:100%;" />
                            </label>
                            <label>\${T.bright} <span id="agt-bright-v">\${stateCfg.brightness ?? 1}</span>
                                <input id="agt-bright" type="range" min="0.3" max="1.5" step="0.05" value="\${stateCfg.brightness ?? 1}" style="width:100%;" />
                            </label>
                            <label>\${T.overlay} <span id="agt-overlay-v">\${stateCfg.overlayAlpha ?? 0.08}</span>
                                <input id="agt-overlay" type="range" min="0" max="0.9" step="0.02" value="\${stateCfg.overlayAlpha ?? 0.08}" style="width:100%;" />
                            </label>
                            <label>\${T.panelOp} <span id="agt-panel-v">\${stateCfg.panelAlpha ?? 0.42}</span>
                                <input id="agt-panel" type="range" min="0.1" max="1" step="0.02" value="\${stateCfg.panelAlpha ?? 0.42}" style="width:100%;" />
                            </label>
                        </div>
                        <div style="display:flex;gap:16px;align-items:center;margin-top:10px;flex-wrap:wrap;">
                            <div style="display:flex;align-items:center;gap:8px;">
                                <span>\${T.fit}</span>
                                <div id="agt-size-dd" style="min-width:110px;"></div>
                            </div>
                            <label class="ag-wui-switch">
                                <input type="checkbox" id="agt-glass" \${stateCfg.glassBlur ? 'checked' : ''} /> <span>\${T.glassBlur}</span>
                            </label>
                            <label style="flex:1;min-width:160px;">\${T.winOp} <span id="agt-winop-v">\${stateCfg.windowOpacity ?? 1}</span>
                                <input id="agt-winop" type="range" min="0.65" max="1" step="0.01" value="\${stateCfg.windowOpacity ?? 1}" style="width:100%;" />
                            </label>
                        </div>
                    </div>

                    <div style="background:\${cardBg};border:1px solid \${borderCol};border-radius:10px;padding:14px;">
                        <div style="font-weight:600;margin-bottom:10px;">\${T.typoTitle}</div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px 16px;">
                            <label>\${T.fscale} <span id="agt-fscale-v">\${stateCfg.fontScale ?? 100}</span>%
                                <input id="agt-fscale" type="range" min="85" max="125" step="5" value="\${stateCfg.fontScale ?? 100}" style="width:100%;" />
                            </label>
                            <div>
                                <div style="margin-bottom:4px;">\${T.chatW}</div>
                                <div id="agt-chatw-dd"></div>
                            </div>
                            <label>\${T.uiFont}
                                <input id="agt-font" type="text" value="\${(stateCfg.customFont || '').replace(/"/g, '&quot;')}" placeholder="e.g. Segoe UI, Inter" style="width:100%;padding:5px 8px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            </label>
                            <label>\${T.monoFont}
                                <input id="agt-monofont" type="text" value="\${(stateCfg.customMonoFont || '').replace(/"/g, '&quot;')}" placeholder="e.g. JetBrains Mono, Cascadia Code" style="width:100%;padding:5px 8px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            </label>
                            <label>\${T.accent}
                                <input id="agt-accent" type="text" value="\${(stateCfg.accentColor || '').replace(/"/g, '&quot;')}" placeholder="e.g. #06b6d4 (empty=default)" style="width:100%;padding:5px 8px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            </label>
                        </div>
                        <div style="display:flex;gap:18px;margin-top:10px;flex-wrap:wrap;">
                            <label class="ag-wui-switch">
                                <input type="checkbox" id="agt-compact" \${stateCfg.compactSidebar ? 'checked' : ''} /> <span>\${T.compact}</span>
                            </label>
                            <label class="ag-wui-switch">
                                <input type="checkbox" id="agt-scroll" \${stateCfg.hideScrollbars ? 'checked' : ''} /> <span>\${T.hideScroll}</span>
                            </label>
                        </div>
                    </div>
                    </div>

                    <div style="background:\${cardBg};border:1px solid \${borderCol};border-radius:10px;padding:14px;margin-top:12px;">
                        <div style="font-weight:600;margin-bottom:6px;">\${T.mpTitle}</div>
                        <div style="font-size:12px;opacity:0.7;margin-bottom:10px;">\${T.mpDesc}</div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px 16px;align-items:end;">
                            <div>
                                <div style="margin-bottom:4px;">\${T.mpMode}</div>
                                <div id="agt-bmode-dd"></div>
                            </div>
                            <div>
                                <div style="margin-bottom:4px;">\${T.mpActive}</div>
                                <div id="agt-bprof-dd"></div>
                            </div>
                        </div>
                        <div style="display:flex;gap:8px;margin-top:10px;">
                            <input id="agt-bprof-new" type="text" placeholder="Add profile name (e.g. Tester2)..." style="flex:1;padding:5px 8px;border-radius:6px;border:1px solid \${borderCol};background:\${inputBg};color:inherit;" />
                            <button id="agt-bprof-add" style="padding:5px 12px;border-radius:6px;border:1px solid \${borderCol};background:\${cardBg};color:inherit;cursor:pointer;">\${T.mpAdd}</button>
                        </div>
                    </div>
                \`;
                container.appendChild(wrap);

                const mountWinUIDropdown = (hostEl, options, initialVal, onSelect, disabled = false) => {
                    let curVal = initialVal;
                    const dd = document.createElement('div');
                    dd.className = 'ag-wui-dd';
                    if (disabled) dd.style.pointerEvents = 'none';
                    const curLabel = (options.find(o => o.value === curVal) || options[0])?.label || '';
                    dd.innerHTML = \`
                        <button type="button" class="ag-wui-dd-btn">
                            <span class="ag-wui-dd-lbl">\${curLabel}</span>
                            <svg class="ag-wui-dd-arrow" width="12" height="12" viewBox="0 0 12 12" fill="none">
                                <path d="M2.5 4.5L6 8L9.5 4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                        </button>
                        <div class="ag-wui-dd-menu"></div>
                    \`;
                    const btn = dd.querySelector('.ag-wui-dd-btn');
                    const lbl = dd.querySelector('.ag-wui-dd-lbl');
                    const menu = dd.querySelector('.ag-wui-dd-menu');
                    const renderOpts = () => {
                        menu.innerHTML = '';
                        options.forEach(o => {
                            const item = document.createElement('div');
                            item.className = 'ag-wui-dd-opt' + (o.value === curVal ? ' selected' : '');
                            item.textContent = o.label;
                            item.addEventListener('click', (e) => {
                                e.stopPropagation();
                                curVal = o.value;
                                lbl.textContent = o.label;
                                dd.classList.remove('open');
                                renderOpts();
                                onSelect(curVal);
                            });
                            menu.appendChild(item);
                        });
                    };
                    renderOpts();
                    btn.addEventListener('click', (e) => {
                        e.stopPropagation();
                        const wasOpen = dd.classList.contains('open');
                        wrap.querySelectorAll('.ag-wui-dd.open').forEach(x => x.classList.remove('open'));
                        if (!wasOpen) dd.classList.add('open');
                    });
                    hostEl.appendChild(dd);
                    return { getValue: () => curVal };
                };

                document.addEventListener('click', () => {
                    wrap.querySelectorAll('.ag-wui-dd.open').forEach(x => x.classList.remove('open'));
                });

                mountWinUIDropdown(
                    wrap.querySelector('#agt-lang-dd'),
                    [
                        { value: 'en', label: 'English' },
                        { value: 'vi', label: 'Tiếng Việt' },
                    ],
                    stateCfg.language || 'vi',
                    async (val) => {
                        renderToolsPanel(container, { ...stateCfg, language: val });
                        try {
                            const updated = await window.agTools?.saveConfig?.({ language: val });
                            if (updated) renderToolsPanel(container, updated);
                        } catch (_) {}
                    }
                );

                mountWinUIDropdown(
                    wrap.querySelector('#agt-timefmt-dd'),
                    [
                        { value: '24h', label: '24h (15:17)' },
                        { value: '12h', label: '12h (Sáng/Chiều)' },
                    ],
                    stateCfg.timeFormat || '24h',
                    (val) => { window.agTools?.saveConfig?.({ timeFormat: val }); }
                );

                mountWinUIDropdown(
                    wrap.querySelector('#agt-theme-dd'),
                    themeNames.map(n => ({ value: n, label: n })),
                    stateCfg.activeTheme || 'Default',
                    async (val) => {
                        const updated = await window.agTools?.saveConfig?.({ __action: 'selectTheme', name: val });
                        if (updated) renderToolsPanel(container, updated);
                    }
                );

                const uiStyleCtrl = mountWinUIDropdown(
                    wrap.querySelector('#agt-uistyle-dd'),
                    [
                        { value: 'default', label: 'Default' },
                        { value: 'winui3', label: 'WinUI3 (Fluent)' },
                    ],
                    stateCfg.uiStyle || 'default',
                    () => pushSave(true),
                    isDefaultTheme
                );

                const sizeCtrl = mountWinUIDropdown(
                    wrap.querySelector('#agt-size-dd'),
                    [
                        { value: 'cover', label: 'Cover' },
                        { value: 'contain', label: 'Contain' },
                        { value: '100% 100%', label: 'Stretch' },
                    ],
                    stateCfg.size || 'cover',
                    () => pushSave(true)
                );

                const chatWCtrl = mountWinUIDropdown(
                    wrap.querySelector('#agt-chatw-dd'),
                    [
                        { value: 'default', label: 'Default' },
                        { value: 'wide', label: 'Wide (960px)' },
                        { value: 'full', label: 'Full Width' },
                    ],
                    stateCfg.chatWidth || 'default',
                    () => pushSave(true)
                );

                const bProfList = Array.isArray(stateCfg.browserProfiles) && stateCfg.browserProfiles.length
                    ? stateCfg.browserProfiles
                    : ['Default', 'Admin', 'Teacher', 'Student', 'Guest'];

                mountWinUIDropdown(
                    wrap.querySelector('#agt-bmode-dd'),
                    [
                        { value: 'shared', label: 'Shared (Default)' },
                        { value: 'per-tab', label: 'Per-Tab Isolated' },
                        { value: 'named', label: 'Named Profile' },
                    ],
                    stateCfg.browserProfileMode || 'shared',
                    (val) => { window.agTools?.saveConfig?.({ browserProfileMode: val }); }
                );

                mountWinUIDropdown(
                    wrap.querySelector('#agt-bprof-dd'),
                    bProfList.map(p => ({ value: p, label: p })),
                    stateCfg.browserActiveProfile || 'Default',
                    (val) => { window.agTools?.saveConfig?.({ browserActiveProfile: val }); }
                );

                wrap.querySelector('#agt-bprof-add').addEventListener('click', async () => {
                    const name = wrap.querySelector('#agt-bprof-new').value.trim();
                    if (!name) return;
                    const nextList = bProfList.includes(name) ? bProfList : [...bProfList, name];
                    const updated = await window.agTools?.saveConfig?.({
                        browserProfiles: nextList,
                        browserActiveProfile: name,
                        browserProfileMode: 'named',
                    });
                    if (updated) renderToolsPanel(container, updated);
                });

                const promptBox = wrap.querySelector('#agt-theme-prompt');
                const promptInput = wrap.querySelector('#agt-theme-name-in');
                let promptMode = null;

                wrap.querySelector('#agt-new-theme').addEventListener('click', () => {
                    promptMode = 'create';
                    promptInput.value = '';
                    promptInput.placeholder = 'New custom theme name...';
                    promptBox.style.display = 'flex';
                    promptInput.focus();
                });

                wrap.querySelector('#agt-ren-theme')?.addEventListener('click', () => {
                    promptMode = 'rename';
                    promptInput.value = stateCfg.activeTheme || '';
                    promptInput.placeholder = 'Rename theme to...';
                    promptBox.style.display = 'flex';
                    promptInput.focus();
                });

                wrap.querySelector('#agt-del-theme')?.addEventListener('click', async () => {
                    const updated = await window.agTools?.saveConfig?.({ __action: 'deleteTheme', name: stateCfg.activeTheme });
                    if (updated) renderToolsPanel(container, updated);
                });

                wrap.querySelector('#agt-theme-cancel').addEventListener('click', () => {
                    promptBox.style.display = 'none';
                    promptMode = null;
                });

                const confirmThemePrompt = async () => {
                    const val = promptInput.value.trim();
                    if (!val || val === 'Default') return;
                    let updated = null;
                    try {
                        if (promptMode === 'create') {
                            updated = await window.agTools?.saveConfig?.({ __action: 'createTheme', name: val });
                        } else if (promptMode === 'rename') {
                            updated = await window.agTools?.saveConfig?.({ __action: 'renameTheme', oldName: stateCfg.activeTheme, newName: val });
                        }
                    } catch (err) {
                        alert('Save error: ' + (err?.message || err));
                        return;
                    }
                    if (updated?.__saveError) {
                        alert('Save error: ' + updated.__saveError);
                    }
                    if (updated) renderToolsPanel(container, updated);
                };
                wrap.querySelector('#agt-theme-confirm').addEventListener('click', confirmThemePrompt);
                promptInput.addEventListener('keydown', (e) => {
                    if (e.key === 'Enter') {
                        e.preventDefault();
                        void confirmThemePrompt();
                    }
                });

                let saveTimer = null;
                const pushSave = (immediate = false) => {
                    const next = {
                        enabled: wrap.querySelector('#agt-enabled').checked,
                        imagePath: wrap.querySelector('#agt-img').value.trim(),
                        blur: parseFloat(wrap.querySelector('#agt-blur').value),
                        brightness: parseFloat(wrap.querySelector('#agt-bright').value),
                        overlayAlpha: parseFloat(wrap.querySelector('#agt-overlay').value),
                        panelAlpha: parseFloat(wrap.querySelector('#agt-panel').value),
                        size: sizeCtrl.getValue(),
                        uiStyle: uiStyleCtrl.getValue(),
                        glassBlur: wrap.querySelector('#agt-glass').checked,
                        windowOpacity: parseFloat(wrap.querySelector('#agt-winop').value),
                        fontScale: parseInt(wrap.querySelector('#agt-fscale').value, 10),
                        chatWidth: chatWCtrl.getValue(),
                        customFont: wrap.querySelector('#agt-font').value.trim(),
                        customMonoFont: wrap.querySelector('#agt-monofont').value.trim(),
                        accentColor: wrap.querySelector('#agt-accent').value.trim(),
                        compactSidebar: wrap.querySelector('#agt-compact').checked,
                        hideScrollbars: wrap.querySelector('#agt-scroll').checked,
                    };
                    wrap.querySelector('#agt-blur-v').textContent = next.blur;
                    wrap.querySelector('#agt-bright-v').textContent = next.brightness;
                    wrap.querySelector('#agt-overlay-v').textContent = next.overlayAlpha;
                    wrap.querySelector('#agt-panel-v').textContent = next.panelAlpha;
                    wrap.querySelector('#agt-winop-v').textContent = next.windowOpacity;
                    wrap.querySelector('#agt-fscale-v').textContent = next.fontScale;

                    clearTimeout(saveTimer);
                    saveTimer = setTimeout(() => {
                        window.agTools?.saveConfig?.(next);
                    }, immediate ? 0 : 120);
                };

                wrap.querySelector('#agt-editor-fields').querySelectorAll('input, select').forEach(el => {
                    el.addEventListener('input', () => pushSave(false));
                    el.addEventListener('change', () => pushSave(true));
                    el.addEventListener('blur', () => pushSave(true));
                });

                wrap.querySelector('#agt-browse').addEventListener('click', async () => {
                    const p = await window.agTools?.pickImage?.();
                    if (p) {
                        wrap.querySelector('#agt-img').value = p;
                        wrap.querySelector('#agt-enabled').checked = true;
                        pushSave(true);
                    }
                });

                wrap.querySelector('#agt-clear-bg').addEventListener('click', () => {
                    wrap.querySelector('#agt-img').value = '';
                    pushSave(true);
                });

                wrap.querySelector('#agt-reset').addEventListener('click', async () => {
                    const r = await window.agTools?.resetConfig?.();
                    if (r) renderToolsPanel(container, r);
                });

                wrap.querySelectorAll('.agt-preset').forEach(btn => {
                    btn.addEventListener('click', () => {
                        const p = btn.dataset.preset;
                        if (p === 'clear') {
                            wrap.querySelector('#agt-blur').value = 0;
                            wrap.querySelector('#agt-overlay').value = 0.08;
                            wrap.querySelector('#agt-panel').value = 0.40;
                            wrap.querySelector('#agt-glass').checked = false;
                        } else if (p === 'glass') {
                            wrap.querySelector('#agt-blur').value = 2;
                            wrap.querySelector('#agt-overlay').value = 0.22;
                            wrap.querySelector('#agt-panel').value = 0.48;
                            wrap.querySelector('#agt-glass').checked = true;
                        } else if (p === 'focus') {
                            wrap.querySelector('#agt-blur').value = 5;
                            wrap.querySelector('#agt-overlay').value = 0.62;
                            wrap.querySelector('#agt-panel').value = 0.72;
                            wrap.querySelector('#agt-glass').checked = false;
                        }
                        wrap.querySelector('#agt-enabled').checked = true;
                        pushSave(true);
                    });
                });
            };

            const injectSettingsTab = () => {
                if (!window.agTools) return;
                if (document.querySelector('[data-ag-tools-tab]')) return;

                const all = document.querySelectorAll('button, a, div, span, li');
                let appearanceEl = null;
                for (const el of all) {
                    const t = (el.textContent || '').trim();
                    if (el.children.length === 0 && (t === 'Appearance' || t === 'Giao diện')) {
                        appearanceEl = el;
                        break;
                    }
                }
                if (!appearanceEl) return;

                let tabRow = appearanceEl;
                let navList = null;
                for (let i = 0; i < 6 && tabRow && tabRow.parentElement; i++) {
                    const p = tabRow.parentElement;
                    const txt = p.textContent || '';
                    if ((txt.includes('General') || txt.includes('Chung')) && (txt.includes('Shortcuts') || txt.includes('Phím tắt') || txt.includes('Models') || txt.includes('Mô hình') || txt.includes('Notifications') || txt.includes('Thông báo'))) {
                        navList = p;
                        break;
                    }
                    tabRow = p;
                }
                if (!navList || !tabRow) return;

                let sidebarCol = navList;
                let settingsRoot = null;
                let contentPane = null;
                for (let i = 0; i < 6 && sidebarCol && sidebarCol.parentElement; i++) {
                    const parent = sidebarCol.parentElement;
                    const siblings = Array.from(parent.children).filter(c => c !== sidebarCol && c.getBoundingClientRect().width > 280);
                    if (siblings.length > 0 && sidebarCol.getBoundingClientRect().width < 340) {
                        settingsRoot = parent;
                        contentPane = siblings[0];
                        break;
                    }
                    sidebarCol = parent;
                }
                if (!settingsRoot || !contentPane) return;

                const myTab = tabRow.cloneNode(true);
                myTab.dataset.agToolsTab = '1';
                myTab.style.cursor = 'pointer';
                myTab.style.marginTop = '2px';
                const innerLeaf = myTab.querySelector('span, div') || myTab;
                if (innerLeaf.children.length === 0) {
                    innerLeaf.textContent = '✦ Antigravity Tools by TruongHieu';
                } else {
                    myTab.textContent = '✦ Antigravity Tools by TruongHieu';
                }
                tabRow.insertAdjacentElement('afterend', myTab);

                let toolsHost = null;
                const showTools = async () => {
                    if (!toolsHost || !toolsHost.isConnected) {
                        toolsHost = document.createElement('div');
                        toolsHost.id = 'ag-tools-host';
                        toolsHost.style.cssText = 'position:relative;z-index:10;flex:1 1 auto;width:100%;height:100%;min-height:420px;overflow:auto;display:block;';
                        contentPane.appendChild(toolsHost);
                    }
                    Array.from(contentPane.children).forEach(ch => {
                        if (ch !== toolsHost) {
                            if (ch.dataset.agOrigDisp === undefined) ch.dataset.agOrigDisp = ch.style.display || '';
                            ch.style.display = 'none';
                        }
                    });
                    toolsHost.style.display = 'block';
                    myTab.style.fontWeight = '700';
                    renderToolsPanel(toolsHost, cfg);
                    try {
                        const liveCfg = await window.agTools.getConfig();
                        if (liveCfg) renderToolsPanel(toolsHost, liveCfg);
                    } catch (_) {}
                };

                const hideTools = () => {
                    if (toolsHost) toolsHost.style.display = 'none';
                    Array.from(contentPane.children).forEach(ch => {
                        if (ch !== toolsHost && ch.dataset.agOrigDisp !== undefined) {
                            ch.style.display = ch.dataset.agOrigDisp;
                        }
                    });
                    myTab.style.fontWeight = '';
                };

                myTab.addEventListener('click', (e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    void showTools();
                }, true);
                sidebarCol.addEventListener('click', (e) => {
                    if (!e.target.closest('[data-ag-tools-tab]')) {
                        hideTools();
                    }
                }, true);
            };

            const setupAppShellProFx = () => {
                let slider = document.getElementById('ag-sidebar-slider');
                let ytBar = document.getElementById('ag-yt-progress');
                if (cfg.uiStyle !== 'winui3') {
                    if (slider) slider.style.opacity = '0';
                    return;
                }
                if (!slider) {
                    slider = document.createElement('div');
                    slider.id = 'ag-sidebar-slider';
                    slider.className = 'ag-sidebar-slider';
                    document.body.appendChild(slider);
                }
                if (!ytBar) {
                    ytBar = document.createElement('div');
                    ytBar.id = 'ag-yt-progress';
                    document.body.appendChild(ytBar);
                }

                const moveSliderTo = (el) => {
                    if (!el || !slider || !document.contains(el)) return;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) {
                        slider.style.opacity = '0';
                        return;
                    }
                    const h = Math.max(14, rect.height * 0.48);
                    const y = rect.top + (rect.height - h) / 2;
                    slider.style.height = h + 'px';
                    slider.style.left = (rect.left + 2) + 'px';
                    slider.style.transform = 'translateY(' + y + 'px)';
                    slider.style.opacity = '1';
                };

                const findMainContentPane = (inDialog) => {
                    if (inDialog) {
                        const kids = Array.from(inDialog.querySelectorAll('div')).filter(d => {
                            const r = d.getBoundingClientRect();
                            return r.width > 320 && r.height > 260 && r.left > inDialog.getBoundingClientRect().left + 140;
                        });
                        return kids[0] || inDialog;
                    }
                    const rootKids = Array.from(document.querySelectorAll('#root > div > div, body > div > div')).filter(d => {
                        const r = d.getBoundingClientRect();
                        return r.left >= 200 && r.width > 400 && r.height > 300;
                    });
                    return rootKids[0] || document.querySelector('main');
                };

                const triggerNavFx = (targetPane) => {
                    if (ytBar) {
                        ytBar.style.transition = 'none';
                        ytBar.style.width = '0%';
                        ytBar.style.opacity = '1';
                        void ytBar.offsetWidth;
                        ytBar.style.transition = 'width 0.22s cubic-bezier(0.2, 0.8, 0.2, 1), opacity 0.2s ease';
                        ytBar.style.width = '72%';
                        setTimeout(() => { ytBar.style.width = '100%'; }, 110);
                        setTimeout(() => { ytBar.style.opacity = '0'; }, 280);
                    }
                    if (targetPane) {
                        targetPane.classList.remove('ag-page-win-in');
                        void targetPane.offsetWidth;
                        targetPane.classList.add('ag-page-win-in');
                    }
                };

                if (!window.__agAppShellHooked) {
                    window.__agAppShellHooked = true;
                    document.addEventListener('click', (e) => {
                        if (window.__agCurUiStyle !== 'winui3') return;
                        if (e.target.closest('#ag-tools-panel')) return;

                        const dialog = e.target.closest('[role="dialog"]');
                        let navItem = e.target.closest('button, a, [role="tab"], [role="button"], [tabindex="0"], div');
                        while (navItem && navItem !== document.body) {
                            const r = navItem.getBoundingClientRect();
                            const inMainSidebar = !dialog && r.left < 60 && r.width >= 120 && r.width <= 290 && r.height >= 24 && r.height <= 56;
                            const inSettingsSidebar = dialog && r.left < dialog.getBoundingClientRect().left + 60 && r.width >= 100 && r.width <= 260 && r.height >= 22 && r.height <= 46;
                            if (inMainSidebar || inSettingsSidebar) {
                                window.__agLastActiveNavItem = navItem;
                                setTimeout(() => moveSliderTo(navItem), 25);
                                triggerNavFx(findMainContentPane(dialog));
                                return;
                            }
                            navItem = navItem.parentElement;
                        }

                        const tabEl = e.target.closest('[role="tab"], [draggable="true"]');
                        if (tabEl && tabEl.getBoundingClientRect().top < 90 && tabEl.getBoundingClientRect().height < 48) {
                            triggerNavFx(findMainContentPane(null));
                        }
                    }, true);

                    window.addEventListener('resize', () => {
                        if (window.__agCurUiStyle === 'winui3' && window.__agLastActiveNavItem) {
                            moveSliderTo(window.__agLastActiveNavItem);
                        }
                    });
                }
                window.__agCurUiStyle = cfg.uiStyle;
                if (window.__agLastActiveNavItem && document.contains(window.__agLastActiveNavItem)) {
                    moveSliderTo(window.__agLastActiveNavItem);
                }
            };

            // 6. Live Vietnamese i18n translator for Antigravity UI
            const VI_DICT = {
                'New Conversation': 'Cuộc trò chuyện mới',
                'Automations': 'Tự động hóa',
                'Plugins': 'Tiện ích mở rộng',
                'Customizations': 'Tùy biến',
                'Projects': 'Dự án',
                'Conversations': 'Hội thoại',
                'Settings': 'Cài đặt',
                'Show More': 'Xem thêm',
                'Show Less': 'Thu gọn',
                'Unread': 'Chưa đọc',
                'Idle': 'Đang chờ',
                'Working': 'Đang chạy',
                'Completed': 'Hoàn thành',
                'Not in Project': 'Ngoài dự án',
                'Give Feedback': 'Góp ý',
                'General': 'Chung',
                'Application': 'Ứng dụng',
                'Appearance': 'Giao diện',
                'Shortcuts': 'Phím tắt',
                'Notifications': 'Thông báo',
                'Models': 'Mô hình AI',
                'Browser': 'Trình duyệt',
                'Account': 'Tài khoản',
                'Sign Out': 'Đăng xuất',
                'Manage': 'Quản lý',
                'Interface Layout': 'Bố cục giao diện',
                'Knowledge Work': 'Nghiên cứu & Soạn thảo',
                'Software Engineering': 'Kỹ thuật phần mềm',
                'Permissions': 'Quyền hạn',
                'Global Permissions': 'Quyền hạn toàn cục',
                'Network access rules': 'Quy tắc truy cập mạng',
                'Terminal sandbox': 'Hộp cát Terminal',
                'This Computer': 'Máy tính này',
                'Remote': 'Từ xa',
                'Advanced': 'Nâng cao',
                'Input Box': 'Ô nhập liệu',
                'Send Messages': 'Gửi tin nhắn',
                'Chat': 'Trò chuyện',
                'Execution': 'Thực thi',
                'Queued Messages': 'Tin nhắn chờ',
                'Queue': 'Xếp hàng',
                'Send Immediately': 'Gửi ngay',
                'Voice mode': 'Chế độ giọng nói',
                'Voice': 'Giọng nói',
                'Microphone': 'Micrô',
                'Volume': 'Âm lượng',
                'System default': 'Mặc định hệ thống',
                'Not set': 'Chưa đặt',
                'Change': 'Thay đổi',
                'Open': 'Mở',
                'Theme': 'Chủ đề',
                'Dark': 'Tối',
                'Light': 'Sáng',
                'System': 'Hệ thống',
                'Font Size': 'Cỡ chữ',
                'Zoom': 'Thu phóng',
                'Updates': 'Cập nhật',
                'Check for Updates': 'Kiểm tra cập nhật',
                'Restart to Update': 'Khởi động lại để cập nhật',
                'Default': 'Mặc định',
                'Reset': 'Đặt lại',
                'No Project': 'Chưa chọn dự án',
                'Request Review': 'Yêu cầu duyệt',
                'Turbo': 'Nhanh (Turbo)',
                'Auto': 'Tự động',
                'Review': 'Xem xét',
                'Approve': 'Chấp thuận',
                'Reject': 'Từ chối',
                'Accept': 'Chấp nhận',
                'Discard': 'Hủy bỏ',
                'Copy': 'Sao chép',
                'Edit': 'Sửa',
                'Retry': 'Thử lại',
                'Stop': 'Dừng',
                'Cancel': 'Hủy',
                'Save': 'Lưu',
                'Close': 'Đóng',
                'Delete': 'Xóa',
                'Rename': 'Đổi tên',
                'Search': 'Tìm kiếm',
                'Filter': 'Lọc',
                'Clear': 'Xóa sạch',
                'Refresh': 'Làm mới',
                'Files': 'Tệp tin',
                'Changes': 'Thay đổi',
                'Files Changed': 'Tệp đã sửa',
                'Terminals': 'Cửa sổ lệnh',
                'Subagents': 'Tác vụ con',
                'Artifacts': 'Tài liệu tạo ra',
                'Allow': 'Cho phép',
                'Deny': 'Từ chối',
                'Always Allow': 'Luôn cho phép',
                'Continue': 'Tiếp tục',
                'Proceed': 'Tiến hành',
                'Done': 'Xong',
                'Failed': 'Thất bại',
                'Loading...': 'Đang tải...',
                'Thinking...': 'Đang suy nghĩ...',
                'File not found': 'Không tìm thấy tệp',
                'Build me a web app': 'Tạo cho tôi một ứng dụng web',
                'Add a Gemini feature to my app': 'Thêm tính năng Gemini vào ứng dụng',
                'Bring over my setup from other Agentic Developer Tools': 'Nhập cài đặt từ công cụ AI khác',
                'Ask anything, @ to mention, / for actions': 'Hỏi bất cứ điều gì, @ để nhắc đến, / để dùng lệnh',
                'Show All': 'Xem tất cả',
                'Learn more.': 'Tìm hiểu thêm.',
                'Configure agent execution, queued message delivery, and permissions.': 'Cấu hình thực thi tác vụ, hàng đợi tin nhắn và quyền hạn.',
                'Simplified interface for research, writing, and everyday tasks.': 'Giao diện tối giản cho nghiên cứu, viết lách và công việc hằng ngày.',
                'Full interface for coding, developer tools, and managing agents.': 'Giao diện đầy đủ cho lập trình, công cụ dev và quản lý tác vụ.',
                'Configure global allowed and denied resource permissions.': 'Cấu hình quyền cho phép và từ chối tài nguyên toàn cục.',
                'Permission preset': 'Mức quyền mặc định',
                'Controls the actions the agent can take.': 'Kiểm soát các hành động mà AI có thể thực hiện.',
                "Default and Auto need the terminal sandbox, which isn't available on this host.": 'Chế độ Mặc định và Tự động cần hộp cát Terminal (chưa khả dụng trên máy này).',
                'Tool permissions': 'Quyền công cụ',
                'Modify permissions for file, terminal, and MCP tools.': 'Chỉnh quyền truy cập tệp, terminal và công cụ MCP.',
                'Configure allowed and denied URLs for reading.': 'Cấu hình các đường dẫn URL được phép hoặc chặn đọc.',
                'Queued messages': 'Tin nhắn chờ',
                'Configure when follow-up messages are sent.': 'Cấu hình thời điểm gửi các tin nhắn tiếp theo.',
                'Keyboard shortcuts': 'Phím tắt',
                'Send message': 'Gửi tin nhắn',
                'Choose which key sends a message in the chat composer.': 'Chọn phím dùng để gửi tin nhắn trong khung chat.',
                'The voice used in Voice mode. Powered by Gemini Live.': 'Giọng nói dùng trong chế độ giọng nói (Gemini Live).',
                'Input device for voice mode and dictation.': 'Thiết bị đầu vào cho chế độ giọng nói và đọc chính tả.',
                "How loud Antigravity's voice is.": 'Mức âm lượng giọng nói của Antigravity.',
                'Manage Antigravity app settings.': 'Quản lý cài đặt ứng dụng Antigravity.',
                'Prevent sleep': 'Hạn chế máy vào chế độ ngủ',
                'Prevent the computer from sleeping while the app is running.': 'Ngăn máy tính tự động ngủ khi ứng dụng đang chạy.',
                'Keep in menu bar': 'Giữ trên thanh menu',
                'Keep the app accessible from the menu bar and running in the background when all windows are closed.': 'Giữ ứng dụng chạy nền và truy cập nhanh từ khay hệ thống khi đóng cửa sổ.',
                'Remote Control': 'Điều khiển từ xa',
                'Enable Remote Control': 'Bật điều khiển từ xa',
                'Work with local agents from another device.': 'Làm việc với các agent trên máy từ thiết bị khác.',
                'Notification settings': 'Cài đặt thông báo',
                "To modify notification settings, open your operating system's system preferences.": 'Để chỉnh thông báo, hãy mở cài đặt thông báo của hệ điều hành.',
                'Open System Preferences': 'Mở Cài đặt Hệ thống',
                'Version': 'Phiên bản',
                'App version': 'Phiên bản ứng dụng',
                'Advanced Settings': 'Cài đặt nâng cao',
                'Manage your notification preferences.': 'Quản lý tùy chọn thông báo của bạn.',
                'Enable notifications for agent': 'Bật thông báo cho tác vụ AI',
                'Show system notifications when your action is needed or the agent finishes.': 'Hiện thông báo hệ thống khi cần bạn xác nhận hoặc khi tác vụ xong.',
                'Sound': 'Âm thanh',
                'Enable sounds for agent': 'Bật âm thanh cho tác vụ AI',
                'Play a sound when your action is needed or the agent finishes.': 'Phát âm thanh khi cần bạn xác nhận hoặc khi tác vụ xong.',
                'Set the volume of agent sounds.': 'Chỉnh âm lượng thông báo của tác vụ AI.',
                'Keyboard shortcuts for quick navigation and control.': 'Phím tắt để điều hướng và thao tác nhanh.',
                'Search shortcuts...': 'Tìm kiếm phím tắt...',
                'Navigation': 'Điều hướng',
                'Open Conversation Picker': 'Mở danh sách hội thoại',
                'Open File Search': 'Mở tìm kiếm tệp',
                'Open Command Palette': 'Mở bảng lệnh (Command Palette)',
                'Close Tab': 'Đóng tab',
                'Go Back': 'Quay lại',
                'Go Forward': 'Tiến tới',
                'New Tab': 'Tab mới',
                'Reopen Closed Tab': 'Mở lại tab vừa đóng',
                'Select Previous Conversation': 'Chọn hội thoại trước',
                'Select Next Conversation': 'Chọn hội thoại tiếp theo',
                'Move Conversation Up': 'Di chuyển hội thoại lên',
                'Move Conversation Down': 'Di chuyển hội thoại xuống',
                'Sends after agent finishes working': 'Sẽ gửi sau khi AI xử lý xong',
                'Empty message': 'Tin nhắn trống',
                'Permissions cannot be changed while the agent is running': 'Không thể thay đổi quyền hạn khi AI đang chạy',
                'Workspace': 'Không gian làm việc',
                'View': 'Hiển thị',
                'Window': 'Cửa sổ',
                'Open Folder': 'Mở thư mục',
                'Open Workspace': 'Mở không gian làm việc',
                'Close Workspace': 'Đóng không gian làm việc',
                'New Window': 'Cửa sổ mới',
                'Zoom In': 'Phóng to',
                'Zoom Out': 'Thu nhỏ',
                'Actual Size': 'Kích thước gốc',
                'Installed': 'Đã cài đặt',
                'Marketplace': 'Chợ tiện ích',
                'Enabled': 'Đang bật',
                'Disabled': 'Đang tắt',
                'Enable': 'Bật',
                'Disable': 'Tắt',
                'Install': 'Cài đặt',
                'Uninstall': 'Gỡ cài đặt',
                'Update': 'Cập nhật',
                'Running': 'Đang chạy',
                'Cancelled': 'Đã hủy',
                'Pending': 'Đang chờ',
                'Active': 'Đang hoạt động',
                'Recent': 'Gần đây',
                'Favorites': 'Yêu thích',
                'Pinned': 'Đã ghim',
                'Archive': 'Lưu trữ',
                'Unarchive': 'Bỏ lưu trữ',
                'Pin': 'Ghim',
                'Unpin': 'Bỏ ghim',
                'Star': 'Đánh dấu sao',
                'Model Selection': 'Chọn mô hình AI',
                'Select Model': 'Chọn mô hình',
                'Default Model': 'Mô hình mặc định',
                'Built-in Browser': 'Trình duyệt tích hợp',
                'Browser Settings': 'Cài đặt trình duyệt',
                'Appearance Settings': 'Cài đặt giao diện',
                'Customize the look and feel of Antigravity.': 'Tùy chỉnh giao diện và trải nghiệm của Antigravity.',
                'Configure available AI models and defaults.': 'Cấu hình các mô hình AI khả dụng và mặc định.',
                'Configure the built-in browser for web tasks and testing.': 'Cấu hình trình duyệt tích hợp cho tác vụ web và kiểm thử.',
                'Review Changes': 'Xem lại thay đổi',
                'Accept All': 'Chấp nhận tất cả',
                'Reject All': 'Từ chối tất cả',
                'Discard All': 'Hủy tất cả',
                'Always run': 'Luôn chạy',
                'Ask every time': 'Hỏi mỗi lần',
                'Agent-assisted': 'AI hỗ trợ',
                'Planning': 'Lập kế hoạch',
                'Fast': 'Nhanh',
                'just now': 'vừa xong',
                'Today': 'Hôm nay',
                'Yesterday': 'Hôm qua',
                'No results found': 'Không tìm thấy kết quả',
                'Learn more': 'Tìm hiểu thêm',
                'Documentation': 'Tài liệu',
                'Support': 'Hỗ trợ',
                'Feedback': 'Phản hồi',
                'Minimize': 'Thu nhỏ xuống khay',
                'Maximize': 'Phóng to cửa sổ',
                'Reset Zoom': 'Đặt lại thu phóng',
                'Create Project': 'Tạo dự án mới',
                'Command Palette': 'Bảng lệnh',
                'Manage project folders and settings.': 'Quản lý thư mục và cài đặt dự án.',
                'Folders': 'Thư mục',
                '+ Add Folder': '+ Thêm thư mục',
                'Add Folder': 'Thêm thư mục',
                'The breakdown below shows token usage from customizations like rules, skills, and MCP. If a budget is exceeded, large rules are demoted to path pointers and large customizations are excluded automatically.': 'Bảng dưới đây hiển thị mức dùng token từ tùy biến như rules, skills và MCP. Nếu vượt ngưỡng, các mục lớn sẽ tự động thu gọn hoặc loại trừ.',
                'There are no customizations enabled.': 'Chưa bật tùy biến nào.',
                'Skills': 'Kỹ năng (Skills)',
                'Global': 'Toàn cục',
                'Unlock the power of agent swarms.': 'Mở khóa sức mạnh làm việc nhóm đa tác vụ AI.',
                'Danger Zone': 'Vùng nguy hiểm',
                'Delete project': 'Xóa dự án',
                'Delete Project': 'Xóa dự án',
                "Configure the agent's visual theme and display preferences.": 'Cấu hình chủ đề giao diện và hiển thị của Antigravity.',
                'Conversation steps': 'Các bước hội thoại',
                'Choose how much detail is shown during a conversation.': 'Chọn mức độ chi tiết hiển thị trong cuộc trò chuyện.',
                'Verbose': 'Chi tiết',
                'Contrast': 'Độ tương phản',
                'Strong': 'Cao',
                'Font': 'Phông chữ',
                'Font size': 'Cỡ chữ',
                'Dark Theme': 'Giao diện tối',
                'Light Theme': 'Giao diện sáng',
                'Preset': 'Mẫu có sẵn',
                'Default Dark': 'Tối mặc định',
                'Default Light': 'Sáng mặc định',
                'Background': 'Màu nền',
                'Foreground': 'Màu chữ',
                'Accent': 'Màu nhấn',
                'Code Preview': 'Xem trước code',
                'Models & Usage': 'Mô hình AI & Hạn mức',
                'Manage your model quota and credits.': 'Quản lý hạn mức mô hình và tín dụng AI.',
                'Plan': 'Gói dịch vụ',
                'Upgrade': 'Nâng cấp',
                'Your Google AI Pro trial has lower rate limits and fewer models than paid Pro. You can upgrade to a paid Google AI Pro or Ultra plan for full access.': 'Bản dùng thử Google AI Pro có giới hạn tốc độ thấp hơn và ít mô hình hơn bản trả phí. Bạn có thể nâng cấp lên Google AI Pro hoặc Ultra để mở khóa đầy đủ.',
                'Model Credits': 'Tín dụng mô hình',
                'Enable AI credit overages': 'Cho phép dùng vượt bằng tín dụng AI',
                "When toggled on, Antigravity will use your AI credits to fulfill model requests once you're out of model quota. Antigravity will always use your model quota first before using AI credits.": 'Khi bật, Antigravity sẽ dùng tín dụng AI khi hết hạn mức mô hình. Hệ thống luôn ưu tiên dùng hạn mức mô hình trước.',
                'Gemini Models': 'Các mô hình Gemini',
                'Weekly Limit Remaining': 'Hạn mức tuần còn lại',
                'Five Hour Limit Remaining': 'Hạn mức 5 giờ còn lại',
                'Configure built-in browser, link opening, and browser subagent preferences.': 'Cấu hình trình duyệt tích hợp, cách mở liên kết và tác vụ trình duyệt.',
                'Open links in': 'Mở liên kết bằng',
                'Choose where links open by default when clicked.': 'Chọn nơi mở liên kết mặc định khi bấm vào.',
                'External Browser': 'Trình duyệt ngoài',
                'Download location': 'Thư mục tải xuống',
                'Folder where files downloaded in the built-in browser are saved.': 'Thư mục lưu tệp tải về từ trình duyệt tích hợp.',
                'Change...': 'Thay đổi...',
                'Browsing history': 'Lịch sử duyệt web',
                'Clear visited URLs and autocomplete suggestions from the built-in browser.': 'Xóa các URL đã truy cập và gợi ý tự động trong trình duyệt tích hợp.',
                'Browser Subagent': 'Tác vụ trình duyệt',
                'Browser actuation rules': 'Quy tắc điều khiển trình duyệt',
                'Configure allowed and denied URLs for the browser subagent. It runs in the built-in browser, so no separate browser install is needed.': 'Cấu hình URL được phép hoặc chặn cho tác vụ trình duyệt. Chạy trực tiếp trên trình duyệt tích hợp.',
                'Split': 'Chia đôi',
                'Split Right': 'Chia sang phải',
                'Split Down': 'Chia xuống dưới',
                'Replace with New': 'Thay bằng tab mới',
                'Conversation Name': 'Tên hội thoại',
                'Conversation ID': 'ID hội thoại',
                'Project Name': 'Tên dự án',
                'Previous Side Panel Tab': 'Tab bảng bên trước',
                'Next Side Panel Tab': 'Tab bảng bên tiếp theo',
                'Open Keyboard Shortcuts': 'Mở phím tắt',
                'Open Settings': 'Mở cài đặt',
                'Conversation': 'Hội thoại',
                'Focus Input': 'Chọn ô nhập liệu',
                'Submit Prompt (Alternate to Enter)': 'Gửi yêu cầu (phím thay thế Enter)',
                'Enter always submits. This adds a second shortcut.': 'Enter luôn gửi. Tùy chọn này thêm phím tắt thứ hai.',
                'Jump to Previous Prompt': 'Nhảy tới yêu cầu trước',
                'Jump to Next Prompt': 'Nhảy tới yêu cầu tiếp theo',
                'Cancel Generation': 'Hủy tạo phản hồi',
                'Toggle Model Selector': 'Bật/tắt chọn mô hình',
                'Toggle Project Selector': 'Bật/tắt chọn dự án',
                'Toggle Environment Selector': 'Bật/tắt chọn môi trường',
                'Toggle Voice Recording': 'Bật/tắt ghi âm giọng nói',
                'Mute Voice Mic': 'Tắt/bật mic giọng nói',
                'Mute Voice Speaker': 'Tắt/bật loa giọng nói',
                'Find in Conversation': 'Tìm trong hội thoại',
                'Find in Pane': 'Tìm trong khung',
                'Add to Chat/Quote': 'Thêm vào Chat / Trích dẫn',
                'Comment on Selection': 'Bình luận vùng chọn',
                'Side Question Selection': 'Hỏi nhanh vùng chọn',
                'Split Conversation Horizontally': 'Chia hội thoại theo chiều ngang',
                'Split Conversation Vertically': 'Chia hội thoại theo chiều dọc',
                'Pin / Unpin Conversation': 'Ghim / Bỏ ghim hội thoại',
                'Archive This Conversation': 'Lưu trữ hội thoại này',
                'Layout Controls': 'Điều khiển bố cục',
                'Toggle Sidebar': 'Ẩn/hiện thanh bên',
                'Toggle Side Panel': 'Ẩn/hiện bảng bên',
                'Toggle Maximize Side Panel': 'Phóng to/thu nhỏ bảng bên',
                'Toggle Overview Panel': 'Ẩn/hiện bảng tổng quan',
                'Toggle Terminal': 'Ẩn/hiện Terminal',
                'Split Terminal': 'Chia đôi Terminal',
                'New Terminal Tab': 'Tab Terminal mới',
                'Terminal: Add to Chat': 'Terminal: Thêm vào Chat',
                'Terminal: Select All': 'Terminal: Chọn tất cả',
                'New Project': 'Dự án mới',
                'Search Projects': 'Tìm kiếm dự án',
                'Local Checkout': 'Bản cục bộ',
                'Ran command': 'Đã chạy lệnh',
                'Edited': 'Đã sửa',
                'Analyzed': 'Đã phân tích',
                'edited file': 'đã sửa tệp',
                'Ran command, edited file': 'Đã chạy lệnh, đã sửa tệp',
                'Editing': 'Đang sửa',
                'Background Tasks': 'Tác vụ chạy nền',
                'Feedback Type': 'Loại góp ý',
                'Bug Report': 'Báo lỗi',
                'Feature Request': 'Đề xuất tính năng',
                'Auth and Billing': 'Tài khoản & Thanh toán',
                'Remote Control Issue': 'Lỗi điều khiển từ xa',
                'General Feedback': 'Góp ý chung',
                'Description': 'Mô tả',
                'Please describe the issue in detail. The more actionable your feedback, the quicker our team can address your request. Some helpful information includes:': 'Vui lòng mô tả chi tiết vấn đề. Thông tin càng cụ thể, đội ngũ hỗ trợ xử lý càng nhanh. Bao gồm:',
                'Steps to reproduce the issue': 'Các bước tái hiện lỗi',
                'Expected behavior': 'Kết quả mong đợi',
                'Actual behavior': 'Kết quả thực tế',
                'Any error messages': 'Thông báo lỗi (nếu có)',
                'Any relevant information': 'Thông tin liên quan khác',
                'Describe the bug you encountered...': 'Mô tả lỗi bạn gặp phải...',
                'Steps to Reproduce': 'Các bước tái hiện',
                'Please list the steps to reproduce the issue': 'Vui lòng liệt kê các bước để tái hiện lỗi',
                'Submit Feedback': 'Gửi góp ý',
                'Expand Diffs': 'Mở rộng phần sửa đổi',
                'Hide Whitespace Changes': 'Ẩn thay đổi khoảng trắng',
                'Copy Content': 'Sao chép nội dung',
                'Download File': 'Tải tệp xuống',
                'Copy Path': 'Sao chép đường dẫn',
                'Show in File Explorer': 'Mở trong File Explorer',
                'Maximize Pane': 'Phóng to khung',
                'Toggle sidebar': 'Ẩn/hiện thanh bên',
                'Viewing Diff': 'Đang xem khác biệt (Diff)',
                'Created': 'Đã tạo',
                'Ran': 'Đã chạy',
                'Run': 'Chạy',
                'edited files': 'đã sửa tệp',
                'Good Response': 'Phản hồi tốt',
                'Bad Response': 'Phản hồi chưa tốt',
                'Manage your plan, credentials, and general preferences.': 'Quản lý gói dịch vụ, thông tin đăng nhập và tùy chọn chung.',
                'Enable telemetry': 'Bật dữ liệu đo lường (Telemetry)',
                'When toggled on, Antigravity collects usage data to help Google enhance performance and features.': 'Khi bật, Antigravity thu thập dữ liệu sử dụng để giúp Google cải thiện hiệu năng và tính năng.',
                'Marketing emails': 'Email tiếp thị',
                'Receive product updates, tips, and promotions from Google Antigravity via email.': 'Nhận thông tin cập nhật sản phẩm, mẹo sử dụng và ưu đãi từ Google Antigravity qua email.',
                'You can upgrade to a Google AI Ultra plan to receive higher rate limits.': 'Bạn có thể nâng cấp lên gói Google AI Ultra để nhận hạn mức cao hơn.',
                'Upgrade to AI Ultra': 'Nâng cấp lên AI Ultra',
                'Remote Agents Data': 'Dữ liệu Agent từ xa',
                'Delete all Remote Agents data': 'Xóa toàn bộ dữ liệu Agent từ xa',
                'Permanently delete your remote conversations, projects, scheduled tasks, connected plugins and settings. Data in the desktop app and your Google account are not affected.': 'Xóa vĩnh viễn hội thoại, dự án, tác vụ hẹn giờ, plugin và cài đặt từ xa. Dữ liệu trên app máy tính và tài khoản Google không bị ảnh hưởng.',
                'Delete All Data': 'Xóa toàn bộ dữ liệu',
                'By using this app, you agree to its': 'Khi sử dụng ứng dụng này, bạn đồng ý với',
                'Terms of Service': 'Điều khoản dịch vụ',
                'Model': 'Mô hình',
                'New': 'Mới',
                'View Usage': 'Xem hạn mức',
                'Usage': 'Hạn mức sử dụng',
                'Weekly limit': 'Hạn mức tuần',
                '5h limit': 'Hạn mức 5 giờ',
                'Claude and GPT models': 'Các mô hình Claude và GPT',
                'Thinking effort': 'Mức độ suy luận',
                'Low': 'Thấp',
                'Medium': 'Trung bình',
                'High': 'Cao',
                'Extra High': 'Rất cao',
                'left': 'còn lại',
                '% left': '%',
                'This Conversation': 'Hội thoại này',
                'Every command requires approval.': 'Mọi lệnh đều cần bạn phê duyệt.',
                'Run all commands without restrictions.': 'Chạy mọi lệnh không giới hạn.',
                'Applies to /btw and messages sent after this turn': 'Áp dụng cho lệnh /btw và các tin nhắn gửi sau lượt này',
                'Hide snow': 'Ẩn tuyết rơi',
                'Show snow': 'Hiện tuyết rơi',
                'Group By': 'Nhóm theo',
                'Sort By': 'Sắp xếp theo',
                'Archived Only': 'Chỉ mục đã lưu trữ',
                'Filters': 'Bộ lọc',
                'Subtitle': 'Phụ đề',
                'Decorations': 'Trang trí',
                'Auto Pin': 'Tự động ghim',
                'Mark All as Read': 'Đánh dấu tất cả đã đọc',
                'Repo': 'Kho mã (Repo)',
                'Environment': 'Môi trường',
                'Status': 'Trạng thái',
                'None': 'Không',
                'Last Updated': 'Cập nhật gần nhất',
                'Last Prompt': 'Yêu cầu gần nhất',
                'Manual Order': 'Sắp xếp thủ công',
                'Last Activity': 'Hoạt động gần nhất',
                'Any time': 'Mọi lúc',
                'All': 'Tất cả',
                'Show Automations': 'Hiện Tự động hóa',
                'Show Plugins': 'Hiện Tiện ích mở rộng',
                'Worktree': 'Cây làm việc (Worktree)',
                'Pull Requests': 'Yêu cầu gộp mã (PR)',
                'Automatically pin conversations when you send a message. Unpin as needed to keep your Pinned list focused.': 'Tự động ghim hội thoại khi bạn gửi tin nhắn. Bỏ ghim khi không cần để danh sách gọn gàng.',
                'Search Conversations': 'Tìm kiếm hội thoại',
                'Commands': 'Lệnh',
                'Search for commands...': 'Tìm kiếm lệnh...',
                'Collapse All Folders': 'Thu gọn tất cả thư mục',
                'Expand All Folders': 'Mở rộng tất cả thư mục',
                'Provide Feedback': 'Gửi góp ý',
                'Download Diagnostics': 'Tải chẩn đoán hệ thống',
                'Toggle Between Light/Dark Themes': 'Chuyển đổi giao diện Sáng/Tối',
                'Connect to SSH Host...': 'Kết nối máy chủ SSH...',
                'Pin This Conversation': 'Ghim hội thoại này',
                'Mark This Conversation as Unread': 'Đánh dấu hội thoại chưa đọc',
                'Rename This Conversation': 'Đổi tên hội thoại này',
                'Copy Conversation Markdown': 'Sao chép Markdown hội thoại',
                'Interrupt Agent': 'Ngắt tác vụ AI',
                'File Picker': 'Chọn tệp',
                'Open Project Picker': 'Mở danh sách dự án',
                'Send Now': 'Gửi ngay',
                'Add Context': 'Thêm ngữ cảnh',
                'Cancel (Ctrl+D)': 'Hủy (Ctrl+D)',
                'Start Voice mode': 'Bật chế độ giọng nói',
                'Record Audio': 'Ghi âm giọng nói',
                'Folder': 'Thư mục',
                'Mentions': 'Nhắc đến (@)',
                'Actions': 'Lệnh nhanh (/)',
                'Set up': 'Thiết lập',
                'Add': 'Thêm',
                'Overview': 'Tổng quan',
                'Search settings': 'Tìm kiếm cài đặt',
                'Configure global network secrets and environment variables for your cloud environments.': 'Cấu hình khóa bí mật mạng và biến môi trường toàn cục cho môi trường đám mây.',
                'Network secrets': 'Khóa bí mật mạng',
                'Never exposed inside your environment. Injected by the proxy only on requests to allowed hosts.': 'Không bao giờ lộ trong môi trường của bạn. Chỉ được chèn qua proxy với các máy chủ cho phép.',
                'No global network secrets saved yet.': 'Chưa lưu khóa bí mật mạng nào.',
                '+ Add secret': '+ Thêm khóa bí mật',
                'Environment variables': 'Biến môi trường',
                'Available directly inside your environment. Code running in the environment can read these values.': 'Có sẵn trực tiếp trong môi trường của bạn. Mã chạy trong môi trường có thể đọc các giá trị này.',
                'No global environment variables saved yet.': 'Chưa lưu biến môi trường nào.',
                '+ Add variable': '+ Thêm biến',
                'Add Network Secret': 'Thêm khóa bí mật mạng',
                'Paste a single KEY=VALUE line or fill fields below': 'Dán một dòng KEY=VALUE hoặc điền các ô bên dưới',
                'Paste .env': 'Dán .env',
                'Name': 'Tên',
                'Secret value': 'Giá trị bí mật',
                'Paste secret key (hidden after saving)': 'Dán khóa bí mật (sẽ ẩn sau khi lưu)',
                'Allowed hosts': 'Máy chủ cho phép',
                'At least one host is required (comma-separated). Leaving this empty does not allow all hosts.': 'Cần ít nhất một máy chủ (cách nhau bằng dấu phẩy). Để trống sẽ không cho phép máy chủ nào.',
                'Auth format': 'Định dạng xác thực',
                'Placeholder env var': 'Biến môi trường giữ chỗ',
                'Your environment gets a fake placeholder value under this name. The proxy swaps in the real secret only on requests to allowed hosts.': 'Môi trường của bạn nhận giá trị giữ chỗ dưới tên này. Proxy chỉ thay bằng khóa thật khi gửi tới máy chủ cho phép.',
                'Save Secret': 'Lưu khóa bí mật',
                'Add Environment Variable': 'Thêm biến môi trường',
                'Code in the environment can read this value directly. Use Network Secrets for API keys instead.': 'Mã trong môi trường có thể đọc trực tiếp giá trị này. Hãy dùng Khóa bí mật mạng cho API key.',
                'Key': 'Khóa (Key)',
                'Value': 'Giá trị',
                'Enter value (hidden after saving; multiline supported)': 'Nhập giá trị (ẩn sau khi lưu; hỗ trợ nhiều dòng)',
                'Save Variable': 'Lưu biến',
                'Hide name and email': 'Ẩn tên và email',
                'Hide your name, email, and profile photo from the greeting, settings, and feedback screens.': 'Ẩn tên, email và ảnh đại diện khỏi màn hình chào, cài đặt và góp ý.',
                'Cloud Agents Data': 'Dữ liệu Cloud Agents',
                'Delete all Cloud Agents data': 'Xóa toàn bộ dữ liệu Cloud Agents',
                'Permanently delete your cloud conversations, projects, scheduled tasks, connected plugins and settings. Data in the desktop app and your Google account are not affected.': 'Xóa vĩnh viễn hội thoại, dự án, tác vụ hẹn giờ, plugin và cài đặt đám mây. Dữ liệu trên app máy tính và tài khoản Google không bị ảnh hưởng.',
                'Chat Layout': 'Bố cục khung chat',
                'Conversation width': 'Độ rộng hội thoại',
                'Configure the maximum width of the conversation panel.': 'Cấu hình độ rộng tối đa của khung hội thoại.',
                'Narrow': 'Hẹp',
                'Wide': 'Rộng',
                'Fill': 'Toàn màn hình',
                'Context and quota indicator': 'Chỉ báo ngữ cảnh & hạn mức',
                'Show how full the context window is next to the send button. Click it for a breakdown and to see your model quota.': 'Hiển thị mức sử dụng cửa sổ ngữ cảnh cạnh nút gửi. Bấm vào để xem chi tiết và hạn mức mô hình.',
                'Accessibility': 'Trợ năng',
                'Screen reader mode': 'Chế độ đọc màn hình',
                'Optimize the interface and terminal output for screen readers.': 'Tối ưu giao diện và đầu ra terminal cho trình đọc màn hình.',
                'Automatic check for updates': 'Tự động kiểm tra cập nhật',
                'Automatically prompt you to restart the app when a new update is available. When disabled, you can check for updates manually from the app menu.': 'Tự động nhắc khởi động lại khi có bản cập nhật mới. Nếu tắt, bạn có thể kiểm tra thủ công từ menu ứng dụng.',
                'Configure what the agent can do in local and cloud conversations.': 'Cấu hình những gì AI có thể làm trong hội thoại cục bộ và đám mây.',
                'This computer': 'Máy tính này',
                'Cloud': 'Đám mây',
                'Controls permissions for cloud conversations.': 'Kiểm soát quyền cho hội thoại đám mây.',
                'Seasonal touches': 'Hiệu ứng theo mùa',
                'Small holiday details through Jan 1': 'Chi tiết trang trí lễ hội đến hết ngày 1/1',
                'Orchestrator Settings': 'Cài đặt Điều phối (Orchestrator)',
                'Choose the models Orchestrator uses. A larger, smarter orchestrator model with a faster, cheaper executor gives high quality for fewer tokens.': 'Chọn mô hình cho Orchestrator. Mô hình điều phối mạnh kết hợp mô hình thực thi nhanh giúp đạt chất lượng cao và tiết kiệm token.',
                'Orchestrator Model': 'Mô hình Điều phối',
                'Plans the work, makes design decisions, and reviews the result. Pick a top-tier model. You can also pick one per conversation from the Orchestrator row in the model menu.': 'Lập kế hoạch, quyết định thiết kế và kiểm tra kết quả. Hãy chọn mô hình mạnh nhất.',
                'Executor Model': 'Mô hình Thực thi',
                'Carries out the plan: searches, edits, builds, and tests. Pick a faster, cheaper model.': 'Thực hiện kế hoạch: tìm kiếm, sửa mã, build và kiểm thử. Hãy chọn mô hình nhanh hơn.',
                'API Keys': 'Khóa API',
                'Enter API key': 'Nhập API key',
                '(single edit)': '(sửa 1 chỗ)',
                '(multiple edits)': '(sửa nhiều chỗ)',
                'Permanently delete': 'Xóa vĩnh viễn',
                'including': 'bao gồm',
                'active conversation.': 'hội thoại đang hoạt động.',
                'active conversations.': 'hội thoại đang hoạt động.',
                'Project': 'Dự án',
                'Confirm Quit': 'Xác nhận thoát',
                'Are you sure you want to quit?': 'Bạn có chắc muốn thoát không?',
                'There may be agents or background tasks running.': 'Có thể đang có tác vụ AI hoặc tiến trình nền đang chạy.',
                'No updates available': 'Không có bản cập nhật mới',
                'Open workspace': 'Mở không gian làm việc',
                'Open workspaces': 'Mở không gian làm việc',
                'Connect to WSL': 'Kết nối WSL',
                'Reopen Locally': 'Mở lại trên máy cục bộ',
                'Select Download Folder': 'Chọn thư mục tải xuống',
                'Sign in': 'Đăng nhập',
                'Quit': 'Thoát',
                'Docs': 'Tài liệu',
                'Restart SSH server': 'Khởi động lại máy chủ SSH',
                'Stop SSH server': 'Dừng máy chủ SSH',
                'Choose a Passkey': 'Chọn khóa bảo mật (Passkey)',
                'Connection info': 'Thông tin kết nối',
                'Local Permissions': 'Quyền trên máy cục bộ',
                'From settings': 'Từ cài đặt',
                'Diff contents are no longer available.': 'Nội dung so sánh (diff) không còn khả dụng.',
                'Failed to load diff contents.': 'Không thể tải nội dung so sánh (diff).',
                'Open SSH Host': 'Mở máy chủ SSH',
                'SSH Host': 'Máy chủ SSH',
                'Connect to SSH Host': 'Kết nối tới máy chủ SSH',
                'Connect to SSH Host...': 'Kết nối tới máy chủ SSH...',
                'Runs on this machine': 'Chạy trên máy này',
                'Runs in a cloud environment': 'Chạy trên môi trường đám mây',
                'Search Hosts...': 'Tìm kiếm máy chủ...',
                'No hosts in ~/.ssh/config yet': 'Chưa có máy chủ nào trong ~/.ssh/config',
                'No hosts in ~/.ssh/config yet. Type one above.': 'Chưa có máy chủ nào trong ~/.ssh/config. Hãy nhập ở trên.',
                'Enter [user@]host[:port], or pick a host from your SSH config. Then create the project in its window.': 'Nhập [user@]host[:port] hoặc chọn máy chủ từ cấu hình SSH. Sau đó tạo dự án trong cửa sổ của nó.',
                'Connect': 'Kết nối',
                'SSH config:': 'Cấu hình SSH:',
                '~/.ssh/config (default)': '~/.ssh/config (mặc định)',
                'Choose File...': 'Chọn tệp...',
                'Filter workspaces': 'Lọc không gian làm việc',
                'Filter projects': 'Lọc dự án',
                'Display Options': 'Tùy chọn hiển thị',
                'New workspace': 'Không gian làm việc mới',
                'New project': 'Dự án mới',
                'Add Workspace': 'Thêm không gian làm việc',
                'Create New Project': 'Tạo dự án mới',
                'Thinking': 'Đang suy nghĩ',
                'Ran command': 'Đã chạy lệnh',
                'Ran commands': 'Đã chạy các lệnh',
                'Running command': 'Đang chạy lệnh',
                'Running commands': 'Đang chạy các lệnh',
                'Ask before sensitive operations.': 'Hỏi trước khi thực hiện thao tác nhạy cảm.',
                'Attach a screenshot (optional)': 'Đính kèm ảnh chụp màn hình (tùy chọn)',
                'Attach Antigravity server logs': 'Đính kèm nhật ký máy chủ Antigravity',
                'Submit': 'Gửi',
                'Thanks for your feedback!': 'Cảm ơn phản hồi của bạn!',
                'Send Message': 'Gửi tin nhắn',
                'Send Message Enter': 'Gửi tin nhắn (Enter)',
                'Explored': 'Đã xem xét',
                'Exploring': 'Đang xem xét',
                'Signing Out...': 'Đang đăng xuất...',
                'One last thing before getting started...': 'Một điều cuối cùng trước khi bắt đầu...',
                'A few things to know, and a couple settings to review.': 'Một vài điều cần biết và một số cài đặt cần xem qua.',
                'Optimized for you': 'Tối ưu cho bạn',
                "Customize your experience across the agent, plugins, and product from the settings and marketplace. We won't show you ads or let advertisers influence what Antigravity says.": 'Tùy chỉnh trải nghiệm tác vụ AI, tiện ích và sản phẩm từ cài đặt và chợ tiện ích. Chúng tôi không hiển thị quảng cáo hay để nhà quảng cáo chi phối nội dung của Antigravity.',
                'Built to help, not hurt': 'Xây dựng để hỗ trợ, không gây hại',
                'Automated safeguards help to protect your conversations from insecure or unsafe content. That being said, users should be aware of potential agentic risks, including data exfiltration.': 'Các cơ chế bảo vệ tự động giúp bảo vệ cuộc trò chuyện khỏi nội dung không an toàn. Tuy nhiên, người dùng vẫn nên lưu ý các rủi ro tiềm ẩn của tác vụ AI tự động, bao gồm rò rỉ dữ liệu.',
                'You are in control': 'Bạn là người kiểm soát',
                "Antigravity's agents are powerful and will help you get a lot done better and faster than before, but still make sure to verify the actions taken by the agent.": 'Tác vụ AI của Antigravity rất mạnh mẽ và giúp bạn hoàn thành công việc nhanh, tốt hơn trước, nhưng hãy luôn kiểm tra lại các hành động do AI thực hiện.',
                'Help us improve Antigravity.': 'Giúp chúng tôi cải thiện Antigravity.',
                'Allow Google to collect and use your Interactions data, subject to the': 'Cho phép Google thu thập và sử dụng dữ liệu tương tác của bạn, tuân theo',
                'Google Antigravity Terms of Service': 'Điều khoản dịch vụ Google Antigravity',
                'Google Privacy Policy': 'Chính sách quyền riêng tư của Google',
                'You can control this from your settings at any point.': 'Bạn có thể điều chỉnh tùy chọn này bất cứ lúc nào trong phần cài đặt.',
                'Stay up to date.': 'Cập nhật thông tin mới.',
                'Sign up for newsletters, tips and tricks, and other notifications about Antigravity.': 'Đăng ký nhận bản tin, mẹo sử dụng và các thông báo khác về Antigravity.',
                'Welcome to Antigravity!': 'Chào mừng đến với Antigravity!',
                'Continue with Google': 'Tiếp tục với Google',
                'Use Business Account': 'Sử dụng tài khoản doanh nghiệp',
                'Having trouble signing in?': 'Gặp sự cố khi đăng nhập?',
                'Copy sign-in link': 'Sao chép liên kết đăng nhập',
                'Trouble signing in? Enter authorization code': 'Gặp sự cố đăng nhập? Nhập mã xác thực',
                'Back': 'Quay lại',
                'Business Account Sign In': 'Đăng nhập tài khoản doanh nghiệp',
                'Continue with Google Cloud': 'Tiếp tục với Google Cloud',
                'Sign in in your browser, then paste the authorization code shown on the callback page.': 'Đăng nhập trên trình duyệt, sau đó dán mã xác thực hiển thị ở trang chuyển hướng.',
                'Authorization code': 'Mã xác thực',
                'Paste authorization code': 'Dán mã xác thực',
                'Submit code': 'Gửi mã',
                'Use Advanced SSO Config': 'Dùng cấu hình SSO nâng cao',
                'Use this if your admin gave you a WIF config. Paste it below to sign in.': 'Dùng tùy chọn này nếu quản trị viên cung cấp cấu hình WIF. Dán vào bên dưới để đăng nhập.',
                'WIF Config': 'Cấu hình WIF',
                'E.g. locations/global/workforcePools...': 'VD: locations/global/workforcePools...',
                'Sign In with SSO': 'Đăng nhập bằng SSO',
                'Available on paid Google AI Pro and Ultra plans. Not included with your current plan.': 'Chỉ khả dụng trên gói trả phí Google AI Pro và Ultra. Không bao gồm trong gói hiện tại của bạn.',
                'Paid Pro': 'Gói Pro',
                'Upgrade for access': 'Nâng cấp để truy cập',
                'Starter Quota': 'Hạn mức khởi đầu',
                'Start paid Pro for Argon & Neon': 'Bắt đầu gói Pro trả phí cho Argon & Neon',
                'Customize Sidebar': 'Tùy chỉnh thanh bên',
                'SSH Host...': 'Máy chủ SSH...',
                'Select a folder.': 'Chọn một thư mục.',
                "Create a project on a machine you reach over SSH. It opens in that host's own window.": 'Tạo dự án trên máy kết nối qua SSH. Dự án sẽ mở trong cửa sổ riêng của máy chủ đó.',
                'Create with Prompt': 'Tạo bằng câu lệnh (Prompt)',
                'No automations yet': 'Chưa có tác vụ tự động hóa nào',
                "Run a prompt on a schedule, like a morning summary of yesterday's changes. Runs show up here.": 'Chạy một câu lệnh theo lịch trình, ví dụ tóm tắt thay đổi hôm qua mỗi sáng. Các lần chạy sẽ hiện ở đây.',
                'Guide me through creating an automated task': 'Hướng dẫn tôi tạo một tác vụ tự động hóa',
                'Untitled': 'Chưa đặt tên',
                'Required': 'Bắt buộc',
                'Create': 'Tạo',
                'Same conversation each run': 'Cùng hội thoại mỗi lần chạy',
                'New conversation each run': 'Hội thoại mới mỗi lần chạy',
                'Uses your local files and tools. Schedules only.': 'Sử dụng tệp và công cụ trên máy cục bộ. Chỉ chạy theo lịch.',
                'Trigger': 'Điều kiện kích hoạt',
                'Scheduled': 'Theo lịch',
                'Every hour': 'Mỗi giờ',
                'Every day': 'Mỗi ngày',
                'Every weekday': 'Mỗi ngày trong tuần',
                'Every week': 'Mỗi tuần',
                'Custom...': 'Tùy chỉnh...',
                'at': 'lúc',
                'Instructions': 'Hướng dẫn',
                'What should the agent do on each run? For example: summarize new bugs assigned to me and anything that changed overnight.': 'AI nên làm gì trong mỗi lần chạy? Ví dụ: tóm tắt các lỗi mới được giao cho tôi và mọi thay đổi qua đêm.',
                'your Google AI Studio key': 'khóa Google AI Studio của bạn',
                'to use Gemini models at API pricing for chats on this computer.': 'để dùng các mô hình Gemini theo giá API cho cuộc trò chuyện trên máy tính này.',
                'Gemini API Key': 'Khóa API Gemini',
                "Choose Antigravity's Voice": 'Chọn giọng nói của Antigravity',
                'Clear and friendly': 'Trong trẻo và thân thiện',
                'Confident and clear': 'Tự tin và rõ ràng',
                'Warm and engaging': 'Ấm áp và lôi cuốn',
                'Warm and approachable': 'Ấm áp và dễ gần',
                'Enter [user@]host[:port], or pick a host from your SSH config.': 'Nhập [user@]host[:port] hoặc chọn máy chủ từ cấu hình SSH.',
                'Then create the project in its window.': 'Sau đó tạo dự án trong cửa sổ của nó.',
                'No hosts in': 'Chưa có máy chủ nào trong',
                'yet. Type one above.': '— hãy nhập ở trên.',
                'Legacy Dark': 'Tối cổ điển',
                'Browser Actuation Permissions': 'Quyền điều khiển trình duyệt',
                'Execute URLs': 'Thực thi URL',
                'Allow/deny agent browser actuation access to specific URLs.': 'Cho phép/từ chối AI điều khiển trình duyệt truy cập các URL cụ thể.',
                'Ask': 'Hỏi',
                'Download files': 'Tải tệp xuống',
                'Allow/deny agent browser file downloads from specific sites.': 'Cho phép/từ chối AI tải tệp qua trình duyệt từ các trang web cụ thể.',
                'Connecting...': 'Đang kết nối...',
                'No projects found': 'Không tìm thấy dự án nào',
                'Stop SSH Server...': 'Dừng máy chủ SSH...',
                'Switch to This Computer': 'Chuyển sang Máy tính này',
                'Switch To': 'Chuyển sang',
                'Upload to Agent': 'Tải lên cho AI',
                'Fork Conversation': 'Rẽ nhánh hội thoại',
                'now': 'vừa xong',
                'Run until the specified goal is completely finished.': 'Chạy cho đến khi mục tiêu được chỉ định hoàn thành hoàn toàn.',
                'Compact the conversation now (summarize history to free up the context window).': 'Thu gọn hội thoại ngay (tóm tắt lịch sử để giải phóng cửa sổ ngữ cảnh).',
                'Run an instruction on a recurring schedule or as a one-time timer.': 'Chạy một chỉ thị theo lịch định kỳ hoặc hẹn giờ một lần.',
                'Invoke a browser agent for web tasks.': 'Gọi tác vụ AI trình duyệt cho các công việc trên web.',
                'Plan carefully before executing a task.': 'Lập kế hoạch cẩn thận trước khi thực hiện tác vụ.',
                'Interview me to align on a plan.': 'Phỏng vấn tôi để thống nhất kế hoạch.',
                'Invoke a team of agents to autonomously tackle large projects.': 'Gọi một nhóm tác vụ AI để tự động xử lý các dự án lớn.',
                'Reflect on recent successes or corrections to capture reusable skills or rules.': 'Tổng kết các thành công hoặc chỉnh sửa gần đây để lưu thành kỹ năng hoặc quy tắc tái sử dụng.',
                'Invoke the Boost multi-agent orchestrator for complex tasks.': 'Gọi bộ điều phối đa tác vụ Boost cho các công việc phức tạp.',
                'Comprehensive guide and reference for the Antigravity Customization System. Use to explain how customizations work, their loading priority, discovery mechanisms, and to guide the creation of skills, rules, plugins, hooks, and MCP servers.': 'Hướng dẫn và tài liệu tham khảo toàn diện cho Hệ thống Tùy biến Antigravity (kỹ năng, quy tắc, plugin, hook và máy chủ MCP).',
                'Provides a comprehensive guide, quick reference, and sitemap for Google Antigravity (AGY), including the Antigravity CLI (agy), Antigravity 2.0, Antigravity IDE, Python SDK, slash commands, keybindings, and customizations (skills, rules, MCP, sidecars). Activate this skill when the user asks questions about how to use, configure, or customize Antigravity, AGY, the agy CLI, the Antigravity IDE, or Antigravity 2.0.': 'Hướng dẫn toàn diện, tra cứu nhanh và sơ đồ tính năng cho Google Antigravity (AGY), CLI, IDE, Python SDK và tùy biến.',
                'Interactive guide to design and create a scheduled background automation. Use this skill when the user wants to create an automated or recurring scheduled task (e.g. "summarize my emails every morning", "every Monday send me a to-do list"). Also triggered by the /automation slash command.': 'Hướng dẫn tương tác để thiết kế và tạo tác vụ tự động hóa chạy nền theo lịch (kích hoạt qua /automation).',
                'How to render rich interactive HTML widgets inline in the chat or as standalone artifacts. Use this skill when you want to show the user diagrams, data visualizations, interactive controls, educational walkthroughs, or any rich visual content beyond plain text and markdown.': 'Cách hiển thị widget HTML tương tác trực tiếp trong khung chat hoặc dạng tài liệu độc lập (biểu đồ, trực quan hóa, điều khiển).',
                "Build, package, and debug MCP Apps for Antigravity: MCP server tools whose results render as interactive UI in the conversation, in the side pane, or full-page from the sidebar. Use when adding a UI to an MCP tool, building or theming the app itself, packaging it as a plugin, or debugging an app that doesn't render or behave as expected.": 'Xây dựng, đóng gói và gỡ lỗi Ứng dụng MCP cho Antigravity (công cụ MCP hiển thị giao diện tương tác).',
                "Migrates the user's MCP servers, skills, slash commands, subagents, and instruction files from other coding agents (Claude Code, Codex, Cursor, Gemini CLI) into one new Antigravity plugin. Use when the user wants to bring over, import, or migrate their setup or config from another agent or tool. Don't use for installing Marketplace plugins or authoring a new plugin from scratch (use the plugin skill).": 'Di chuyển máy chủ MCP, kỹ năng, lệnh gạch chéo, tác vụ phụ và tệp hướng dẫn từ công cụ AI khác (Claude Code, Codex, Cursor, Gemini CLI) sang Antigravity.',
                'Automatically migrate legacy workflows to modern skills across global and workspace configurations. Scans for existing workflows, creates target SKILL.md files, and safely archives old workflow files.': 'Tự động chuyển đổi các quy trình (workflow) cũ sang kỹ năng SKILL.md hiện đại và lưu trữ tệp cũ an toàn.',
                'How to manage and create plugins — namespaced bundles of skills, agents, rules, MCP servers and hooks that install, enable and disable as a single unit. Use this skill when the user wants to enable, disable, install or uninstall a plugin, when they want to create a new plugin, or when a new customization should be packaged into a plugin rather than left loose. Also triggered by the /plugin slash command. Don’t use for the underlying customization system itself — discovery roots, loading priority, or authoring a standalone skill, agent, rule, hook or MCP server outside a plugin; see the customizations guide skill for those.': 'Cách quản lý và tạo plugin (gói kỹ năng, tác vụ AI, quy tắc, máy chủ MCP và hook cài đặt/bật tắt đồng bộ).',
                "How to manage and create plugins — namespaced bundles of skills, agents, rules, MCP servers and hooks that install, enable and disable as a single unit. Use this skill when the user wants to enable, disable, install or uninstall a plugin, when they want to create a new plugin, or when a new customization should be packaged into a plugin rather than left loose. Also triggered by the /plugin slash command. Don't use for the underlying customization system itself — discovery roots, loading priority, or authoring a standalone skill, agent, rule, hook or MCP server outside a plugin; see the customizations guide skill for those.": 'Cách quản lý và tạo plugin (gói kỹ năng, tác vụ AI, quy tắc, máy chủ MCP và hook cài đặt/bật tắt đồng bộ).',
                'How to write and run a dynamic workflow script with the \x60run_workflow\x60 tool: a Python script that orchestrates many agents with \x60agent\x60, \x60parallel\x60, \x60pipeline\x60, and \x60phase\x60. Use when a task splits into many independent or staged pieces of agent work (fan out over files, modules, bugs, or review angles, then aggregate), or when the user asks for a workflow. Don’t use for a single delegated task (use a subagent) or for legacy workflow files (see migrate-workflows).': 'Cách viết và chạy kịch bản luồng công việc động bằng công cụ \x60run_workflow\x60 (điều phối nhiều tác vụ Python song song/nối tiếp).',
                "How to write and run a dynamic workflow script with the \x60run_workflow\x60 tool: a Python script that orchestrates many agents with \x60agent\x60, \x60parallel\x60, \x60pipeline\x60, and \x60phase\x60. Use when a task splits into many independent or staged pieces of agent work (fan out over files, modules, bugs, or review angles, then aggregate), or when the user asks for a workflow. Don't use for a single delegated task (use a subagent) or for legacy workflow files (see migrate-workflows).": 'Cách viết và chạy kịch bản luồng công việc động bằng công cụ \x60run_workflow\x60 (điều phối nhiều tác vụ Python song song/nối tiếp).',
                'Select Environment': 'Chọn môi trường',
                'New Worktree': 'Worktree mới',
                'Worktrees are available for Git repositories': 'Worktree chỉ khả dụng cho kho lưu trữ Git',
                'Select Project': 'Chọn dự án',
                'Automatically decide if commands run.': 'Tự động quyết định có chạy lệnh hay không.',
                'Browse': 'Duyệt',
                'Rules': 'Quy tắc',
                'Browse rules': 'Duyệt quy tắc',
                'Search conversations': 'Tìm kiếm hội thoại',
                'Install or enable the Google Drive plugin in Customizations to search files with @drive: or paste Drive links': 'Cài đặt hoặc bật tiện ích Google Drive trong Tùy biến để tìm tệp bằng @drive: hoặc dán liên kết Drive',
                "Customize your experience across the agent, plugins, and product from the settings and marketplace. We won't show you ads or let advertisers influence what": 'Tùy chỉnh trải nghiệm tác vụ AI, tiện ích và sản phẩm từ cài đặt và chợ tiện ích. Chúng tôi không hiển thị quảng cáo hay để nhà quảng cáo chi phối những gì',
                'says.': 'nói.',
                "'s agents are powerful and will help you get a lot done better and faster than before, but still make sure to verify the actions taken by the agent.": ' có các tác vụ AI rất mạnh mẽ, giúp bạn hoàn thành công việc nhanh và tốt hơn trước, nhưng hãy luôn kiểm tra lại hành động do AI thực hiện.',
                'Sign up for newsletters, tips and tricks, and other notifications about': 'Đăng ký nhận bản tin, mẹo sử dụng và các thông báo khác về',
                'Telemetry is turned off for your account.': 'Tính năng thu thập dữ liệu (Telemetry) đã được tắt cho tài khoản của bạn.',
                'does not collect any of your prompts, content, or model responses but will still collect general usage patterns (e.g., feature adoption, active user counts).': 'không thu thập bất kỳ câu lệnh, nội dung hay phản hồi mô hình nào của bạn, nhưng vẫn thu thập các mẫu sử dụng chung (ví dụ: mức độ dùng tính năng, số người dùng hoạt động).',
                'Model quota reached': 'Đã đạt hạn mức mô hình',
                'Select another model': 'Chọn mô hình khác',
                'See plans': 'Xem các gói',
                'See plans.': 'Xem các gói.',
                'Individual quota reached. Please upgrade your subscription to increase your limits.': 'Đã hết hạn mức cá nhân. Vui lòng nâng cấp gói để tăng giới hạn.',
                'Free users and Google AI Plus users receive the minimum base limits on Antigravity. You can upgrade to Google AI Pro or above to receive higher rate limits.': 'Người dùng miễn phí và Google AI Plus nhận hạn mức cơ bản tối thiểu trên Antigravity. Bạn có thể nâng cấp lên Google AI Pro trở lên để nhận giới hạn cao hơn.',
                'Explored file': 'Đã xem tệp',
                'Explored files': 'Đã xem các tệp',
                'Exploring file': 'Đang xem tệp',
                'Exploring files': 'Đang xem các tệp',
            };
            const viDuration = (s) => s
                .replace(/(\\d+)\\s*(?:days?|d)\\b/gi, '$1 ngày')
                .replace(/(\\d+)\\s*(?:hours?|hrs?|h)\\b/gi, '$1 giờ')
                .replace(/(\\d+)\\s*(?:minutes?|mins?|m)\\b/gi, '$1 phút')
                .replace(/(\\d+)\\s*(?:seconds?|secs?|s)\\b/gi, '$1 giây');
            const translateDynamic = (trim) => {
                if (VI_DICT[trim]) return VI_DICT[trim];
                const normTrim = trim.replace(/[\\u2018\\u2019]/g, "'").replace(/\\u2026/g, '...').replace(/^\\.\\s+/, '').replace(/\\s+/g, ' ').trim();
                if (normTrim !== trim && VI_DICT[normTrim]) return VI_DICT[normTrim];
                if (/[›>❯▸»]/.test(trim) && !trim.includes('<')) {
                    const parts = trim.split(/\s*([›>❯▸»])\s*/);
                    if (parts.length >= 3 && parts.length <= 9) {
                        let changed = false;
                        const out = parts.map((p, i) => {
                            if (i % 2 === 1) return ' ' + p + ' ';
                            const cleanP = p.replace(/\u00a0/g, ' ').trim();
                            const t = VI_DICT[cleanP];
                            if (t) { changed = true; return t; }
                            return p;
                        }).join('');
                        if (changed) return out;
                    }
                }
                let m = trim.match(/^Worked for (.+)$/);
                if (m) return 'Đã xử lý trong ' + viDuration(m[1]);
                m = trim.match(/^Thinking for (.+)$/);
                if (m) return 'Đang suy nghĩ trong ' + viDuration(m[1]);
                m = trim.match(/^Thought for (.+)$/);
                if (m) return 'Đã suy nghĩ trong ' + viDuration(m[1]);
                m = trim.match(/^(\\d+) files? changed$/);
                if (m) return m[1] + ' tệp đã thay đổi';
                m = trim.match(/^(\\d+)\\s*m\\s+ago$/i);
                if (m) return m[1] + ' phút trước';
                m = trim.match(/^(\\d+)\\s*h\\s+ago$/i);
                if (m) return m[1] + ' giờ trước';
                m = trim.match(/^(\\d+)\\s*d\\s+ago$/i);
                if (m) return m[1] + ' ngày trước';
                m = trim.match(/^(\\d+)\\s+min(?:utes?)?\\s+ago$/i);
                if (m) return m[1] + ' phút trước';
                m = trim.match(/^(\\d+)\\s+hr(?:s|ours?)?\\s+ago$/i);
                if (m) return m[1] + ' giờ trước';
                m = trim.match(/^(\\d+)\\s+days?\\s+ago$/i);
                if (m) return m[1] + ' ngày trước';
                m = trim.match(/^Editing\\s+(.+)$/);
                if (m) return 'Đang sửa ' + m[1];
                m = trim.match(/^Edited\\s+(.+)$/);
                if (m) return 'Đã sửa ' + m[1];
                m = trim.match(/^Reading\\s+(.+)$/);
                if (m) return 'Đang đọc ' + m[1];
                m = trim.match(/^Read\\s+(.+)$/);
                if (m) return 'Đã đọc ' + m[1];
                m = trim.match(/^Created\\s+(.+)$/);
                if (m) return 'Đã tạo ' + m[1];
                m = trim.match(/^Running\\s+(.+)$/);
                if (m) return 'Đang chạy ' + m[1];
                m = trim.match(/^Ran\\s+(.+?)\\s+·\\s+Exited with code (\\d+)$/);
                if (m) return 'Đã chạy ' + m[1] + ' · Thoát với mã ' + m[2];
                m = trim.match(/^Ran\\s+(.+)$/);
                if (m) return 'Đã chạy ' + m[1];
                m = trim.match(/^(\\d+)\\s+days?$/i);
                if (m) return m[1] + ' ngày';
                m = trim.match(/^(\\d+(?:s|m|h|d)(?:\\s+\\d+(?:s|m|h|d))*)$/);
                if (m) return viDuration(m[1]);
                if (/^(?:Explored|Edited|Read|Created|Searched|Ran)\\b/i.test(trim) && trim.includes(',')) {
                    const segs = trim.split(/\\s*,\\s*/);
                    let ok = false;
                    const trSegs = segs.map((seg, idx) => {
                        const s = seg.trim();
                        const cap = idx === 0;
                        let r = null;
                        let sm;
                        if (/^explored\\s+files?$/i.test(s)) r = cap ? 'Đã xem tệp' : 'đã xem tệp';
                        else if ((sm = s.match(/^explored\\s+(\\d+)\\s+files?$/i))) r = (cap ? 'Đã xem ' : 'đã xem ') + sm[1] + ' tệp';
                        else if (/^ran\\s+commands?$/i.test(s)) r = cap ? 'Đã chạy lệnh' : 'đã chạy lệnh';
                        else if ((sm = s.match(/^ran\\s+(\\d+)\\s+commands?$/i))) r = (cap ? 'Đã chạy ' : 'đã chạy ') + sm[1] + ' lệnh';
                        else if (/^edited\\s+files?$/i.test(s)) r = cap ? 'Đã sửa tệp' : 'đã sửa tệp';
                        else if ((sm = s.match(/^edited\\s+(\\d+)\\s+files?$/i))) r = (cap ? 'Đã sửa ' : 'đã sửa ') + sm[1] + ' tệp';
                        else if (/^searched\\s+files?$/i.test(s)) r = cap ? 'Đã tìm kiếm tệp' : 'đã tìm kiếm tệp';
                        else if ((sm = s.match(/^searched\\s+(\\d+)\\s+files?$/i))) r = (cap ? 'Đã tìm kiếm ' : 'đã tìm kiếm ') + sm[1] + ' tệp';
                        else if (/^read\\s+files?$/i.test(s)) r = cap ? 'Đã đọc tệp' : 'đã đọc tệp';
                        else if (/^created\\s+files?$/i.test(s)) r = cap ? 'Đã tạo tệp' : 'đã tạo tệp';
                        if (r) { ok = true; return r; }
                        return seg;
                    });
                    if (ok) return trSegs.join(', ');
                }
                m = trim.match(/^Explored\\s+(\\d+)\\s+files?$/);
                if (m) return 'Đã xem ' + m[1] + ' tệp';
                m = trim.match(/^Exploring\\s+(\\d+)\\s+files?$/);
                if (m) return 'Đang xem ' + m[1] + ' tệp';
                m = trim.match(/^Your plan:\\s*(.+)$/);
                if (m) return 'Gói của bạn: ' + m[1];
                m = trim.match(/^Upgrade to (.+)$/);
                if (m) return 'Nâng cấp lên ' + m[1];
                m = trim.match(/^Higher limits on (.+)$/);
                if (m) return 'Hạn mức cao hơn ở ' + m[1];
                m = trim.match(/^You can upgrade to a (.+) plan to receive higher rate limits\\.$/);
                if (m) return 'Bạn có thể nâng cấp lên gói ' + m[1] + ' để nhận hạn mức cao hơn.';
                m = trim.match(/^Resets in (.+)$/);
                if (m) return 'Làm mới sau ' + viDuration(m[1]);
                m = trim.match(/^(\\d+%)\\s+left$/);
                if (m) return 'Còn lại ' + m[1];
                m = trim.match(/^%\\s*left$/i);
                if (m) return '%';
                m = trim.match(/^(January|February|March|April|May|June|July|August|September|October|November|December)\\s+(\\d{1,2}),\\s+(\\d{4})\\s+at\\s+(\\d{1,2}):(\\d{2})\\s+(AM|PM)$/i);
                if (m) {
                    const months = { january:1, february:2, march:3, april:4, may:5, june:6, july:7, august:8, september:9, october:10, november:11, december:12 };
                    const mon = months[m[1].toLowerCase()];
                    const day = parseInt(m[2], 10);
                    let hr = parseInt(m[4], 10);
                    const ampm = m[6].toUpperCase();
                    const dayStr = (day <= 10 ? 'Mùng ' : 'Ngày ') + day;
                    if ((cfg.timeFormat || '24h') === '12h') {
                        const period = ampm === 'AM' ? 'Sáng' : 'Chiều';
                        return dayStr + ' tháng ' + mon + ' năm ' + m[3] + ', ' + String(hr).padStart(2, '0') + ':' + m[5] + ' ' + period;
                    }
                    if (ampm === 'PM' && hr < 12) hr += 12;
                    if (ampm === 'AM' && hr === 12) hr = 0;
                    return dayStr + ' tháng ' + mon + ' năm ' + m[3] + ', ' + String(hr).padStart(2, '0') + ':' + m[5];
                }
                m = trim.match(/^Permanently delete (.+) including (\\d+) active conversations?\\.$/);
                if (m) return 'Xóa vĩnh viễn ' + m[1] + ' cùng ' + m[2] + ' cuộc trò chuyện đang có.';
                m = trim.match(/^You have used some of your weekly limit, it will fully refresh in (.+)\\.$/);
                if (m) return 'Bạn đã dùng một phần hạn mức tuần, sẽ làm mới sau ' + viDuration(m[1]) + '.';
                m = trim.match(/^You have used some of your 5-hour limit, it will fully refresh in (.+)\\.$/);
                if (m) return 'Bạn đã dùng một phần hạn mức 5 giờ, sẽ làm mới sau ' + viDuration(m[1]) + '.';
                m = normTrim.match(/^Error\\s+Individual quota reached\\. Please upgrade your subscription to increase your limits\\. Resets in (.+?)\\.?$/i);
                if (m) return 'Lỗi: Đã hết hạn mức cá nhân. Vui lòng nâng cấp gói để tăng giới hạn. Làm mới sau ' + viDuration(m[1]) + '.';
                m = normTrim.match(/^Your plan's baseline quota will refresh on (\\d{1,2})\\/(\\d{1,2})\\/(\\d{4}),\\s*(\\d{1,2}):(\\d{2}):(\\d{2})\\s*(AM|PM)\\.(.*)$/i);
                if (m) {
                    const mon = parseInt(m[1], 10);
                    const day = parseInt(m[2], 10);
                    let hr = parseInt(m[4], 10);
                    const ampm = m[7].toUpperCase();
                    const dayStr = (day <= 10 ? 'Mùng ' : 'Ngày ') + day;
                    let timeStr;
                    if ((cfg.timeFormat || '24h') === '12h') {
                        timeStr = String(hr).padStart(2, '0') + ':' + m[5] + ':' + m[6] + ' ' + (ampm === 'AM' ? 'Sáng' : 'Chiều');
                    } else {
                        if (ampm === 'PM' && hr < 12) hr += 12;
                        if (ampm === 'AM' && hr === 12) hr = 0;
                        timeStr = String(hr).padStart(2, '0') + ':' + m[5] + ':' + m[6];
                    }
                    const rest = (m[8] || '').trim();
                    const baseMsg = 'Hạn mức cơ bản của gói sẽ làm mới vào ' + dayStr + ' tháng ' + mon + ' năm ' + m[3] + ', ' + timeStr + '.';
                    if (!rest) return baseMsg;
                    if (/Free users and Google AI Plus users/i.test(rest)) {
                        return baseMsg + ' Người dùng miễn phí và Google AI Plus nhận hạn mức cơ bản tối thiểu trên Antigravity. Bạn có thể nâng cấp lên Google AI Pro trở lên để nhận giới hạn cao hơn.';
                    }
                    return baseMsg + ' ' + rest;
                }
                m = normTrim.match(/^Enter\\s+\\[user@\\]host\\[:port\\],\\s+or pick a host from your SSH config\\.\\s*Then create the project in its window\\.$/i);
                if (m) return 'Nhập [user@]host[:port] hoặc chọn máy chủ từ cấu hình SSH. Sau đó tạo dự án trong cửa sổ của nó.';
                m = normTrim.match(/^No hosts in\\s+(.+?)\\s+yet\\.\\s*Type one above\\.$/i);
                if (m) return 'Chưa có máy chủ nào trong ' + m[1] + '. Hãy nhập ở trên.';
                m = normTrim.match(/^(\\d{1,2}):(\\d{2})\\s*(AM|PM)$/i);
                if (m) {
                    let hr = parseInt(m[1], 10);
                    const ampm = m[3].toUpperCase();
                    if ((cfg.timeFormat || '24h') === '12h') {
                        return String(hr).padStart(2, '0') + ':' + m[2] + ' ' + (ampm === 'AM' ? 'Sáng' : 'Chiều');
                    }
                    if (ampm === 'PM' && hr < 12) hr += 12;
                    if (ampm === 'AM' && hr === 12) hr = 0;
                    return String(hr).padStart(2, '0') + ':' + m[2];
                }
                m = normTrim.match(/^(.+?)\\s+\\((XHigh|High|Medium|Low)\\)$/);
                if (m) {
                    const lvl = { XHigh: 'Rất cao', High: 'Cao', Medium: 'Trung bình', Low: 'Thấp' }[m[2]] || m[2];
                    return m[1] + ' (' + lvl + ')';
                }
                m = normTrim.match(/^Starting\\s+the\\s+Antigravity\\s+server\\s+on\\s+(.+?)\\.\\.\\.$/i);
                if (m) return 'Đang khởi động máy chủ Antigravity trên ' + m[1] + '...';
                m = normTrim.match(/^Connecting\\s+to\\s+the\\s+Antigravity\\s+server\\s+on\\s+(.+?)\\.\\.\\.$/i);
                if (m) return 'Đang kết nối tới máy chủ Antigravity trên ' + m[1] + '...';
                m = normTrim.match(/^Connecting\\s+to\\s+(.+?)\\.\\.\\.$/i);
                if (m) return 'Đang kết nối tới ' + m[1] + '...';
                m = normTrim.match(/^Connecting\\s+to\\s+(.+)$/i);
                if (m) return 'Đang kết nối tới ' + m[1];
                m = normTrim.match(/^\\(Preview & Quota Heavy\\)\\s+Run a swarm:(.*)$/i);
                if (m) return '(Xem trước & Tốn hạn mức) Chạy bầy tác vụ (swarm): nhiều tác vụ AI làm việc song song trên cùng một nhiệm vụ.';
                m = normTrim.match(/^This window's agents, files, and terminals are on (.+?)\\.?$/i);
                if (m) return 'Các tác vụ AI, tệp và terminal của cửa sổ này đang chạy trên ' + m[1] + '.';
                if (m) return 'Đang kết nối tới ' + m[1];
                m = normTrim.match(/^Connected\\s+to\\s+(.+)$/i);
                if (m) return 'Đã kết nối tới ' + m[1];
                m = normTrim.match(/^Downloading\\s+the\\s+Antigravity\\s+server\\s+on\\s+(.+?)\\.\\.\\.$/i);
                if (m) return 'Đang tải máy chủ Antigravity trên ' + m[1] + '...';
                m = normTrim.match(/^Password\\s+for\\s+(.+)$/i);
                if (m) return 'Mật khẩu cho ' + m[1];
                m = normTrim.match(/^(.+?)'s\\s+password:$/i);
                if (m) return 'Mật khẩu của ' + m[1] + ':';
                m = normTrim.match(/^You're\\s+signing\\s+in\\s+on\\s+(.+?)\\.\\s*Your\\s+sign-in\\s+stays\\s+on\\s+that\\s+machine\\.$/i);
                if (m) return 'Bạn đang đăng nhập trên ' + m[1] + '. Phiên đăng nhập sẽ lưu trên máy đó.';
                m = normTrim.match(/^Couldn't\\s+connect\\s+to\\s+(.+)$/i);
                if (m) return 'Không thể kết nối tới ' + m[1];
                m = normTrim.match(/^Use\\s+([A-Z][a-z]{1,15})$/);
                if (m) return 'Dùng giọng ' + m[1];
                m = trim.match(/^No settings match\\s*(.*)$/);
                if (m) return 'Không có cài đặt nào khớp' + (m[1] ? ' ' + m[1] : '');
                m = trim.match(/^You have hit your weekly limit, it refreshes in (.+?)\\. (?:If on|On) a supported paid plan, you can use AI credits in the interim or upgrade to a higher tier\\.$/i);
                if (m) return 'Bạn đã chạm hạn mức tuần, sẽ làm mới sau ' + viDuration(m[1]) + '. Nếu đang dùng gói trả phí được hỗ trợ, bạn có thể dùng tín dụng AI tạm thời hoặc nâng cấp gói.';
                m = trim.match(/^You have hit your weekly limit, the 5-hour limit does not currently apply\\. Your weekly limit will fully refresh in (.+)\\.$/);
                if (m) return 'Bạn đã chạm hạn mức tuần, hạn mức 5 giờ hiện không áp dụng. Hạn mức tuần sẽ làm mới sau ' + viDuration(m[1]) + '.';
                m = trim.match(/^Welcome back, ([^.]+)\\. Where should we pick up\\?$/);
                if (m) return 'Chào mừng trở lại, ' + m[1] + '. Tiếp tục từ đâu nào?';
                m = trim.match(/^Good to see you, ([^.]+)\\. What's next\\?$/);
                if (m) return 'Rất vui được gặp lại, ' + m[1] + '. Tiếp theo làm gì nào?';
                m = trim.match(/^Hey ([^,]+), what should we build today\\?$/);
                if (m) return 'Chào ' + m[1] + ', hôm nay chúng ta xây dựng gì nào?';
                return null;
            };
            const translateAntigravityUI = () => {
                const wantVi = (cfg.language || 'en') === 'vi';
                if (!window.__agOrigTextMap) window.__agOrigTextMap = new WeakMap();
                if (!window.__agTransTextMap) window.__agTransTextMap = new WeakMap();
                if (!window.__agOrigPlaceholderMap) window.__agOrigPlaceholderMap = new WeakMap();

                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
                    acceptNode: (n) => {
                        const p = n.parentElement;
                        if (!p || p.closest('#ag-tools-panel, [data-ag-tools-tab], pre, code, .monaco-editor, textarea, input')) {
                            return NodeFilter.FILTER_REJECT;
                        }
                        return NodeFilter.FILTER_ACCEPT;
                    }
                });
                let node;
                while ((node = walker.nextNode())) {
                    const lastTrans = window.__agTransTextMap.get(node);
                    // If React updated this reused Text node to a different string, reset its original cache!
                    if (lastTrans !== undefined && node.nodeValue !== lastTrans) {
                        window.__agOrigTextMap.delete(node);
                        window.__agTransTextMap.delete(node);
                    }
                    const orig = window.__agOrigTextMap.get(node);
                    const curTrim = (node.nodeValue || '').trim();
                    if (wantVi) {
                        const rawOrig = orig === undefined ? curTrim : orig.trim();
                        const isPctLeft = /^%\\s*left$/i.test(rawOrig);
                        let vi = translateDynamic(rawOrig);
                        if (!vi && node.parentElement && node.parentElement.getBoundingClientRect().left < 280) {
                            const sm = rawOrig.match(/^(\\d+)(m|h|d|w)$/);
                            if (sm) {
                                const unit = { m: ' phút', h: ' giờ', d: ' ngày', w: ' tuần' }[sm[2]];
                                vi = sm[1] + unit;
                            }
                        }
                        if (orig === undefined && vi) {
                            window.__agOrigTextMap.set(node, node.nodeValue);
                            const nextVal = node.nodeValue.replace(curTrim, vi);
                            node.nodeValue = nextVal;
                            window.__agTransTextMap.set(node, nextVal);
                            if (isPctLeft && node.parentElement) node.parentElement.dataset.agLeftPrefix = '1';
                        } else if (orig !== undefined && vi && curTrim !== vi) {
                            const nextVal = orig.replace(orig.trim(), vi);
                            node.nodeValue = nextVal;
                            window.__agTransTextMap.set(node, nextVal);
                            if (isPctLeft && node.parentElement) node.parentElement.dataset.agLeftPrefix = '1';
                        }
                    } else if (orig !== undefined && node.nodeValue !== orig) {
                        node.nodeValue = orig;
                        window.__agTransTextMap.delete(node);
                        if (node.parentElement?.dataset?.agLeftPrefix) delete node.parentElement.dataset.agLeftPrefix;
                    }
                }

                document.querySelectorAll('input[placeholder], textarea[placeholder]').forEach(el => {
                    if (el.closest('#ag-tools-panel')) return;
                    const origPh = window.__agOrigPlaceholderMap.get(el);
                    if (wantVi) {
                        const ph = el.getAttribute('placeholder') || '';
                        const vi = origPh === undefined ? translateDynamic(ph) : translateDynamic(origPh);
                        if (origPh === undefined && vi) {
                            window.__agOrigPlaceholderMap.set(el, ph);
                            el.setAttribute('placeholder', vi);
                        } else if (origPh !== undefined && vi) {
                            el.setAttribute('placeholder', vi);
                        }
                    } else if (origPh !== undefined) {
                        el.setAttribute('placeholder', origPh);
                    }
                });
            };

            const setupVietnameseSearch = () => {
                if (window.__agViSearchHooked) return;
                window.__agViSearchHooked = true;
                const stripVi = (s) => (s || '')
                    .toLowerCase()
                    .normalize('NFD')
                    .replace(/[\u0300-\u036f]/g, '')
                    .replace(/đ/g, 'd')
                    .replace(/\s+/g, ' ')
                    .trim();

                const aliases = {
                    'thong bao': 'notifications',
                    'am thanh': 'sound',
                    'am luong': 'volume',
                    'giao dien': 'appearance',
                    'chung': 'general',
                    'ung dung': 'application',
                    'phim tat': 'shortcuts',
                    'mo hinh': 'models',
                    'trinh duyet': 'browser',
                    'tai khoan': 'account',
                    'cap nhat': 'updates',
                    'chong ngu': 'prevent sleep',
                    'ngu may': 'prevent sleep',
                    'tu dong': 'automatic',
                    'ngon ngu': 'language',
                    'tieng viet': 'language',
                    'anh nen': 'wallpaper',
                    'hinh nen': 'wallpaper',
                    'phong chu': 'font',
                    'co chu': 'font scale',
                    'gio': 'time format',
                    'tro nang': 'accessibility',
                    'doc man hinh': 'screen reader',
                    'ho so': 'profile',
                    'tuy chinh': 'custom',
                    'mau': 'theme',
                    'giao dien toi': 'dark',
                    'giao dien sang': 'light',
                    'mua': 'seasonal',
                    'tuyet': 'seasonal',
                    'dieu phoi': 'orchestrator',
                    'thuc thi': 'executor',
                    'xoa': 'delete',
                    'dang xuat': 'sign out',
                    'nang cap': 'upgrade',
                    'han muc': 'limit',
                    'du an': 'project',
                    'hoi thoai': 'conversation',
                    'quyen': 'permissions',
                    'giong noi': 'voice',
                    'tep': 'file',
                    'thu muc': 'folder',
                    'tac vu': 'tasks',
                    'lenh': 'commands',
                    'thanh cong cu': 'toolbar',
                    'thanh menu': 'menu bar',
                    'dieu khien tu xa': 'remote',
                    'bao mat': 'security',
                    'mang': 'network',
                };

                const viDictLower = new Map();
                const viToEnMap = [];
                for (const [en, vi] of Object.entries(VI_DICT)) {
                    const enLow = en.toLowerCase().trim();
                    const vn = stripVi(vi);
                    if (enLow && vn) {
                        viDictLower.set(enLow, vn);
                        if (enLow.length <= 40) viToEnMap.push([vn, enLow]);
                    }
                }
                for (const [vn, enLow] of Object.entries(aliases)) {
                    viToEnMap.push([vn, enLow]);
                }

                const toViNorm = (raw) => {
                    if (!raw) return '';
                    const trim = String(raw).trim();
                    if (!trim) return '';
                    const low = trim.toLowerCase();
                    const mapped = viDictLower.get(low);
                    if (mapped) return mapped;
                    const tr = translateDynamic(trim);
                    return tr ? stripVi(tr) : stripVi(trim);
                };

                window.__agViSearchMatch = (entry, token) => {
                    try {
                        if ((cfg.language || 'en') !== 'vi' || !entry || !token) return 0;
                        const tNorm = stripVi(token);
                        if (!tNorm) return 0;
                        const lbl = toViNorm(entry.label);
                        if (lbl) {
                            if (lbl.startsWith(tNorm)) return 4;
                            if (lbl.includes(' ' + tNorm)) return 3;
                            if (lbl.includes(tNorm)) return 2;
                        }
                        const extra = [
                            toViNorm(entry.screenLabel || entry.screen || ''),
                            toViNorm(entry.section || ''),
                            toViNorm(entry.description || ''),
                            ...(entry.keywords || []).map(k => toViNorm(k))
                        ].join(' ');
                        if (extra.includes(tNorm)) return 1;
                        const aliasEn = aliases[tNorm];
                        if (aliasEn) {
                            const rawEn = [entry.label, entry.screenLabel || entry.screen, entry.section, entry.description, ...(entry.keywords || [])].join(' ').toLowerCase();
                            if (rawEn.includes(aliasEn)) return 2;
                        }
                        return 0;
                    } catch (_) {
                        return 0;
                    }
                };
            };

            const injectSshKeyRow = () => {
                const sshCfgEl = document.querySelector('[data-testid="ssh-config-file"]');
                if (!sshCfgEl || document.getElementById('ag-ssh-key-row')) return;
                const modal = sshCfgEl.closest('[role="dialog"]') || sshCfgEl.parentElement;
                if (!modal) return;
                const isVi = (cfg.language || 'en') === 'vi';
                const row = document.createElement('div');
                row.id = 'ag-ssh-key-row';
                row.style.cssText = 'display:flex;flex-direction:column;gap:5px;margin-top:6px;padding:7px 9px;border-radius:8px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.09);';
                row.innerHTML =
                    '<div style="display:flex;align-items:center;gap:6px;">' +
                        '<span style="font-size:12px;opacity:0.8;white-space:nowrap;">' + (isVi ? 'Khóa SSH (tùy chọn):' : 'SSH Key (optional):') + '</span>' +
                        '<input id="ag-ssh-key-input" type="text" placeholder="' + (isVi ? 'Đường dẫn file khóa (vd ~/.ssh/id_ed25519)' : 'Private key path (e.g. ~/.ssh/id_ed25519)') + '" style="flex:1;min-width:0;height:26px;padding:0 8px;border-radius:6px;background:rgba(0,0,0,0.28);border:1px solid rgba(255,255,255,0.14);color:inherit;font-size:12px;outline:none;" />' +
                        '<button id="ag-ssh-key-pick" type="button" style="height:26px;padding:0 9px;border-radius:6px;background:rgba(255,255,255,0.09);border:1px solid rgba(255,255,255,0.16);color:inherit;font-size:12px;cursor:pointer;white-space:nowrap;">' + (isVi ? 'Chọn khóa...' : 'Browse...') + '</button>' +
                    '</div>' +
                    '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">' +
                        '<span style="font-size:11px;opacity:0.65;">' + (isVi ? 'Mẹo: Mật khẩu sẽ hỏi khi bấm Kết nối (có tùy chọn Nhớ mật khẩu).' : 'Tip: Password prompt opens on Connect (with Remember option).') + '</span>' +
                        '<button id="ag-ssh-clear-pw" type="button" style="height:22px;padding:0 7px;border-radius:5px;background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.12);color:inherit;font-size:11px;cursor:pointer;white-space:nowrap;">' + (isVi ? 'Xóa MK đã lưu' : 'Clear saved PW') + '</button>' +
                    '</div>';
                sshCfgEl.insertAdjacentElement('afterend', row);

                const keyInput = row.querySelector('#ag-ssh-key-input');
                const pickBtn = row.querySelector('#ag-ssh-key-pick');
                const clearPwBtn = row.querySelector('#ag-ssh-clear-pw');
                clearPwBtn?.addEventListener('click', async () => {
                    await window.agTools?.clearSshSecrets?.();
                    if (clearPwBtn) {
                        clearPwBtn.textContent = isVi ? 'Đã xóa!' : 'Cleared!';
                        setTimeout(() => { clearPwBtn.textContent = isVi ? 'Xóa MK đã lưu' : 'Clear saved PW'; }, 1500);
                    }
                });
                const getHostVal = () => {
                    const hostInp = modal.querySelector('input[placeholder*="user@host"], input[type="text"]:not(#ag-ssh-key-input)');
                    return hostInp ? hostInp.value : '';
                };
                pickBtn?.addEventListener('click', async () => {
                    const picked = await window.agTools?.pickSshKey?.();
                    if (picked && keyInput) {
                        keyInput.value = picked;
                        await window.agTools?.saveSshKey?.(getHostVal(), picked);
                    }
                });
                const syncKey = () => {
                    const kp = (keyInput?.value || '').trim();
                    if (kp) window.agTools?.saveSshKey?.(getHostVal(), kp);
                };
                keyInput?.addEventListener('change', syncKey);
                modal.querySelectorAll('button').forEach((btn) => {
                    if (btn.id === 'ag-ssh-key-pick') return;
                    btn.addEventListener('mousedown', syncKey, true);
                });
            };

            window.__agCurrentPatchPanels = patchPanels;
            window.__agCurrentClearPanels = clearCachedPanels;
            window.__agCurrentTranslateUI = translateAntigravityUI;
            if (!window.__agWebNotifHooked && typeof window.Notification === 'function') {
                window.__agWebNotifHooked = true;
                const OrigWebNotif = window.Notification;
                const trWebNotif = (s) => {
                    if (typeof s !== 'string') return s;
                    let m = s.match(/^Agent finished:\\s*(.+)$/i);
                    if (m) return 'Tác vụ AI đã xong: ' + m[1];
                    m = s.match(/^(?:Agent needs input|Action required):\\s*(.+)$/i);
                    if (m) return 'Tác vụ AI cần bạn xác nhận: ' + m[1];
                    m = s.match(/^Agent error:\\s*(.+)$/i);
                    if (m) return 'Tác vụ AI gặp lỗi: ' + m[1];
                    return s;
                };
                function PatchedWebNotif(title, options) {
                    if ((cfg.language || 'en') === 'vi') {
                        title = trWebNotif(title);
                        if (options && typeof options === 'object') {
                            options = { ...options };
                            if (options.body) options.body = trWebNotif(options.body);
                        }
                    }
                    return new OrigWebNotif(title, options);
                }
                PatchedWebNotif.prototype = OrigWebNotif.prototype;
                PatchedWebNotif.permission = OrigWebNotif.permission;
                if (OrigWebNotif.requestPermission) PatchedWebNotif.requestPermission = OrigWebNotif.requestPermission.bind(OrigWebNotif);
                window.Notification = PatchedWebNotif;
            }
            patchPanels();
            injectSettingsTab();
            injectSshKeyRow();
            translateAntigravityUI();
            setupVietnameseSearch();
            setupAppShellProFx();
            setTimeout(() => { window.__agCurrentPatchPanels?.(); window.__agCurrentTranslateUI?.(); }, 400);
            setTimeout(() => { window.__agCurrentPatchPanels?.(); window.__agCurrentTranslateUI?.(); }, 1200);

            if (!window.__agBgObserver && document.body) {
                let raf = null;
                let inTranslate = false;
                const schedulePatch = () => {
                    if (!inTranslate) {
                        try {
                            inTranslate = true;
                            window.__agCurrentTranslateUI?.();
                        } finally {
                            inTranslate = false;
                        }
                    }
                    if (raf) return;
                    raf = requestAnimationFrame(() => {
                        raf = null;
                        window.__agCurrentPatchPanels?.();
                        injectSettingsTab();
                        injectSshKeyRow();
                    });
                };
                window.__agBgObserver = new MutationObserver(schedulePatch);
                window.__agBgObserver.observe(document.body, { childList: true, subtree: true, characterData: true });
                window.__agThemeObserver = new MutationObserver(() => {
                    window.__agCurrentClearPanels?.();
                    setTimeout(() => window.__agCurrentPatchPanels?.(), 50);
                    setTimeout(() => window.__agCurrentPatchPanels?.(), 250);
                });
                window.__agThemeObserver.observe(document.documentElement, {
                    attributes: true,
                    attributeFilter: ['class', 'data-theme', 'data-color-scheme', 'style']
                });
                window.__agThemeObserver.observe(document.body, {
                    attributes: true,
                    attributeFilter: ['class', 'data-theme', 'data-color-scheme', 'style']
                });
                setInterval(() => {
                    window.__agCurrentPatchPanels?.();
                    injectSettingsTab();
                    window.__agCurrentTranslateUI?.();
                }, 800);
            }
        })();`;

        void hubContents.executeJavaScript(applyJs).catch(() => {});
    } catch (_) {}
}
"""


def read_asar(asar_path: Path):
    raw = asar_path.read_bytes()
    _u0, u1, _u2, u3 = struct.unpack("<4I", raw[:16])
    header_json = raw[16 : 16 + u3].decode("utf-8")
    header = json.loads(header_json)
    data_offset = 8 + u1
    return header, data_offset, raw


def extract_asar_file(header: dict, data_offset: int, raw: bytes, rel_path: str) -> bytes:
    node = header
    for part in rel_path.split("/"):
        node = node["files"][part]
    offset = data_offset + int(node["offset"])
    return raw[offset : offset + int(node["size"])]


def repack_asar(asar_path: Path, replacements: dict[str, bytes]) -> None:
    header, data_offset, raw = read_asar(asar_path)
    chunks: list[bytes] = []
    current_offset = 0

    def walk(node: dict, prefix: str = ""):
        nonlocal current_offset
        if "files" not in node:
            return
        for name, child in node["files"].items():
            rel = f"{prefix}/{name}" if prefix else name
            if "files" in child:
                walk(child, rel)
            else:
                if child.get("unpacked"):
                    continue
                if rel in replacements:
                    data = replacements[rel]
                else:
                    old_off = data_offset + int(child["offset"])
                    old_size = int(child["size"])
                    data = raw[old_off : old_off + old_size]
                child["offset"] = str(current_offset)
                child["size"] = len(data)
                if "integrity" in child:
                    h = hashlib.sha256(data).hexdigest()
                    child["integrity"] = {
                        "algorithm": "SHA256",
                        "hash": h,
                        "blockSize": 4194304,
                        "blocks": [h],
                    }
                chunks.append(data)
                current_offset += len(data)

    walk(header)
    json_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    json_len = len(json_bytes)
    aligned_len = (json_len + 3) & ~3
    pad = b"\x00" * (aligned_len - json_len)
    prefix = struct.pack("<4I", 4, aligned_len + 8, aligned_len + 4, json_len)

    tmp_path = asar_path.with_suffix(".asar.tmp")
    with open(tmp_path, "wb") as f:
        f.write(prefix)
        f.write(json_bytes)
        f.write(pad)
        for c in chunks:
            f.write(c)
    os.replace(tmp_path, asar_path)


def is_patched(asar_path: Path) -> bool:
    header, data_offset, raw = read_asar(asar_path)
    utils_js = extract_asar_file(header, data_offset, raw, "dist/utils.js").decode("utf-8", errors="replace")
    preload_js = extract_asar_file(header, data_offset, raw, "dist/preload.js").decode("utf-8", errors="replace")
    wcv_js = extract_asar_file(header, data_offset, raw, "dist/wcvBrowserRegistry.js").decode("utf-8", errors="replace")
    return PATCH_MARKER in utils_js and PRELOAD_MARKER in preload_js and WCV_MARKER in wcv_js


def ensure_patched(asar_path: Path) -> bool:
    if not asar_path.exists():
        raise FileNotFoundError(f"Could not find Antigravity app.asar at: {asar_path}")

    backup_path = asar_path.with_suffix(".asar.bak")
    header, data_offset, raw = read_asar(asar_path)
    utils_js = extract_asar_file(header, data_offset, raw, "dist/utils.js").decode("utf-8")
    preload_js = extract_asar_file(header, data_offset, raw, "dist/preload.js").decode("utf-8")
    wcv_js = extract_asar_file(header, data_offset, raw, "dist/wcvBrowserRegistry.js").decode("utf-8")

    if PATCH_MARKER in utils_js and PRELOAD_MARKER in preload_js and WCV_MARKER in wcv_js:
        if not backup_path.exists():
            shutil.copy2(asar_path, backup_path)
        return False

    has_any_old_hook = (
        "__AG_CUSTOM_APPEARANCE_HOOK_" in utils_js
        or PRELOAD_MARKER in preload_js
        or WCV_MARKER in wcv_js
    )
    if not has_any_old_hook:
        # Fresh unpatched app.asar (first install or after Antigravity auto-update): refresh backup
        shutil.copy2(asar_path, backup_path)
    elif backup_path.exists():
        b_header, b_off, b_raw = read_asar(backup_path)
        utils_js = extract_asar_file(b_header, b_off, b_raw, "dist/utils.js").decode("utf-8")
        preload_js = extract_asar_file(b_header, b_off, b_raw, "dist/preload.js").decode("utf-8")
        wcv_js = extract_asar_file(b_header, b_off, b_raw, "dist/wcvBrowserRegistry.js").decode("utf-8")

    use_crlf = "\r\n" in utils_js
    norm_u = utils_js.replace("\r\n", "\n")
    target_u = "        const handleDidFinishLoad = () => {\n            if (!win.isDestroyed?.() && !hubContents.isDestroyed?.()) {\n                void applyStoredZoomLevel();\n            }\n        };"
    if target_u not in norm_u:
        raise RuntimeError("Could not locate handleDidFinishLoad hook point in dist/utils.js")
    rep_u = (
        "        const handleDidFinishLoad = () => {\n"
        "            if (!win.isDestroyed?.() && !hubContents.isDestroyed?.()) {\n"
        "                void applyStoredZoomLevel();\n"
        "                __agApplyCustomAppearance(hubContents, true);\n"
        "            }\n"
        "        };"
    )
    patched_u = norm_u.replace(target_u, rep_u, 1) + "\n" + HOOK_JS
    if use_crlf:
        patched_u = patched_u.replace("\n", "\r\n")

    use_crlf_p = "\r\n" in preload_js
    norm_p = preload_js.replace("\r\n", "\n")
    target_p = "electron_1.contextBridge.exposeInMainWorld('nativeStorage', storageAPI);"
    if target_p not in norm_p:
        raise RuntimeError("Could not locate contextBridge hook point in dist/preload.js")
    patched_p = norm_p.replace(target_p, target_p + "\n" + PRELOAD_HOOK_JS, 1)
    if use_crlf_p:
        patched_p = patched_p.replace("\n", "\r\n")

    use_crlf_w = "\r\n" in wcv_js
    norm_w = wcv_js.replace("\r\n", "\n")
    target_w = "    async acquire(parentWindow, hubSender, request) {"
    if target_w not in norm_w:
        raise RuntimeError("Could not locate acquire() hook point in dist/wcvBrowserRegistry.js")
    rep_w = "    async acquire(parentWindow, hubSender, request) {\n        request = __agResolveMultiProfileRequest(this, request);"
    patched_w = norm_w.replace(target_w, rep_w, 1) + "\n" + WCV_HOOK_JS
    if use_crlf_w:
        patched_w = patched_w.replace("\n", "\r\n")

    repack_payload = {
        "dist/utils.js": patched_u.encode("utf-8"),
        "dist/preload.js": patched_p.encode("utf-8"),
        "dist/wcvBrowserRegistry.js": patched_w.encode("utf-8"),
    }

    # Enable SSH_ASKPASS password/passphrase prompts on Windows inside dist/remote/privateDir.js & sshAskpass.js
    try:
        src_hdr, src_off, src_raw = (b_header, b_off, b_raw) if (has_any_old_hook and backup_path.exists()) else (header, data_offset, raw)
        priv_js = extract_asar_file(src_hdr, src_off, src_raw, "dist/remote/privateDir.js").decode("utf-8")
        ask_js = extract_asar_file(src_hdr, src_off, src_raw, "dist/remote/sshAskpass.js").decode("utf-8")

        priv_patched = priv_js.replace(
            "    if (stat.uid !== process.getuid?.()) {\n        return 'not yours';\n    }\n    return (stat.mode & 0o022) === 0 ? undefined : 'others can write to it';",
            "    if (process.platform === 'win32') return undefined;\n    if (stat.uid !== process.getuid?.()) {\n        return 'not yours';\n    }\n    return (stat.mode & 0o022) === 0 ? undefined : 'others can write to it';",
            1,
        ).replace(
            "    if (stat.uid !== process.getuid?.()) {\r\n        return 'not yours';\r\n    }\r\n    return (stat.mode & 0o022) === 0 ? undefined : 'others can write to it';",
            "    if (process.platform === 'win32') return undefined;\r\n    if (stat.uid !== process.getuid?.()) {\r\n        return 'not yours';\r\n    }\r\n    return (stat.mode & 0o022) === 0 ? undefined : 'others can write to it';",
            1,
        )

        ask_n = ask_js.replace("\r\n", "\n")
        ask_n = ask_n.replace(
            "function canPrompt() {\n    return process.platform !== 'win32';\n}",
            "function canPrompt() {\n    return true;\n}",
            1,
        )
        ask_n = ask_n.replace(
            "    const wrapper = path.join(binDir, 'agy-askpass');\n    await fs.promises.mkdir(binDir, { recursive: true, mode: 0o700 });\n    const stat = await fs.promises.lstat(binDir);\n    if (!stat.isDirectory() || stat.uid !== process.getuid?.()) {\n        throw cantPrompt(`${binDir} must be a folder of yours.`);\n    }\n    // E.g. made under umask 002.\n    if ((stat.mode & 0o022) !== 0) {\n        await fs.promises.chmod(binDir, stat.mode & 0o7755);\n    }\n    try {\n        await writeIfChanged(helper, HELPER, 0o600);\n        await writeIfChanged(wrapper, (0, nodeWrapper_1.nodeWrapperScript)(nodeBinary, helper), 0o700);\n    }",
            "    const isWin = process.platform === 'win32';\n    const wrapper = path.join(binDir, isWin ? 'agy-askpass.cmd' : 'agy-askpass');\n    await fs.promises.mkdir(binDir, { recursive: true, mode: 0o700 });\n    const stat = await fs.promises.lstat(binDir);\n    if (!stat.isDirectory() || (!isWin && stat.uid !== process.getuid?.())) {\n        throw cantPrompt(`${binDir} must be a folder of yours.`);\n    }\n    if (!isWin && (stat.mode & 0o022) !== 0) {\n        await fs.promises.chmod(binDir, stat.mode & 0o7755);\n    }\n    try {\n        await writeIfChanged(helper, HELPER, 0o600);\n        const wrapBody = isWin ? `@echo off\\r\\nset ELECTRON_RUN_AS_NODE=1\\r\\n\"${nodeBinary}\" \"${helper}\" %*\\r\\n` : (0, nodeWrapper_1.nodeWrapperScript)(nodeBinary, helper);\n        await writeIfChanged(wrapper, wrapBody, 0o700);\n    }",
            1,
        )
        ask_n = ask_n.replace(
            "    // E.g. userData on a noexec mount: ssh would get no answers.\n    await fs.promises.access(wrapper, fs.constants.X_OK).catch(() => {\n        throw cantPrompt(`${wrapper} can't run (is its folder mounted noexec?).`);\n    });",
            "    if (!isWin) {\n        await fs.promises.access(wrapper, fs.constants.X_OK).catch(() => {\n            throw cantPrompt(`${wrapper} can't run (is its folder mounted noexec?).`);\n        });\n    }",
            1,
        )
        ask_n = ask_n.replace(
            "    const current = stat?.isFile() && stat.uid === process.getuid?.()\n        ? await fs.promises.readFile(file, 'utf8').catch(() => null)\n        : null;",
            "    const current = stat?.isFile() && (process.platform === 'win32' || stat.uid === process.getuid?.())\n        ? await fs.promises.readFile(file, 'utf8').catch(() => null)\n        : null;",
            1,
        )
        ask_n = ask_n.replace(
            "    await fs.promises.chmod(file, mode);",
            "    if (process.platform !== 'win32') await fs.promises.chmod(file, mode);",
            1,
        )
        ask_n = ask_n.replace(
            "        this.ask = ask;",
            "        this.ask = ask;\n        this.pipeId = crypto.randomBytes(12).toString('hex');",
            1,
        )
        ask_n = ask_n.replace(
            "        const dir = await (0, privateDir_1.makePrivateDir)(userDataDir, \"answer ssh's prompts\", (d) => Buffer.byteLength(path.join(d, 's')) > MAX_SOCKET_PATH_BYTES\n            ? `too long a path for a socket (over ${MAX_SOCKET_PATH_BYTES} bytes)`\n            : undefined);",
            "        const dir = await (0, privateDir_1.makePrivateDir)(userDataDir, \"answer ssh's prompts\", (d) => process.platform === 'win32' ? undefined : (Buffer.byteLength(path.join(d, 's')) > MAX_SOCKET_PATH_BYTES ? `too long a path for a socket (over ${MAX_SOCKET_PATH_BYTES} bytes)` : undefined));",
            1,
        )
        ask_n = ask_n.replace(
            "    get socketPath() {\n        return path.join(this.dir, 's');\n    }",
            "    get socketPath() {\n        return process.platform === 'win32' ? `\\\\\\\\.\\\\pipe\\\\agy-askpass-${this.pipeId}` : path.join(this.dir, 's');\n    }",
            1,
        )
        ask_n = ask_n.replace(
            "            ...(process.platform === 'linux' && base.DISPLAY === undefined\n                ? { DISPLAY: '.' }\n                : {}),",
            "            ...((process.platform === 'linux' || process.platform === 'win32') && base.DISPLAY === undefined\n                ? { DISPLAY: '.' }\n                : {}),",
            1,
        )
        repack_payload["dist/remote/privateDir.js"] = priv_patched.encode("utf-8")
        repack_payload["dist/remote/sshAskpass.js"] = ask_n.encode("utf-8")

        # Add "Remember password" checkbox + Vietnamese UI + secure storage to sshPrompts.js & sshPromptPreload.js
        prompts_js = extract_asar_file(src_hdr, src_off, src_raw, "dist/remote/sshPrompts.js").decode("utf-8").replace("\r\n", "\n")
        preload_p_js = extract_asar_file(src_hdr, src_off, src_raw, "dist/remote/sshPromptPreload.js").decode("utf-8").replace("\r\n", "\n")

        secret_store_helper = """
function __agSshSecretStore(action, key, value) {
    try {
        const fs = require('fs');
        const fp = path.join(electron_1.app.getPath('userData'), 'ssh_secrets.json');
        let db = {};
        if (fs.existsSync(fp)) {
            try { db = JSON.parse(fs.readFileSync(fp, 'utf8')) || {}; } catch (_) { db = {}; }
        }
        const canEnc = electron_1.safeStorage && typeof electron_1.safeStorage.isEncryptionAvailable === 'function' && electron_1.safeStorage.isEncryptionAvailable();
        if (action === 'get') {
            const rec = db[key];
            if (!rec) return null;
            if (rec.enc && canEnc) return electron_1.safeStorage.decryptString(Buffer.from(rec.val, 'base64'));
            return Buffer.from(rec.val, 'base64').toString('utf8');
        }
        if (action === 'set') {
            if (canEnc) {
                db[key] = { enc: true, val: electron_1.safeStorage.encryptString(String(value)).toString('base64') };
            } else {
                db[key] = { enc: false, val: Buffer.from(String(value), 'utf8').toString('base64') };
            }
            fs.writeFileSync(fp, JSON.stringify(db, null, 2), { encoding: 'utf8', mode: 0o600 });
            return true;
        }
        if (action === 'del') {
            if (key in db) {
                delete db[key];
                fs.writeFileSync(fp, JSON.stringify(db, null, 2), { encoding: 'utf8', mode: 0o600 });
            }
            return true;
        }
    } catch (_) {}
    return null;
}
function __agGetUiLang() {
    try {
        const fs = require('fs');
        const cfgPath = path.join(electron_1.app.getPath('userData'), 'custom_appearance.json');
        if (fs.existsSync(cfgPath)) {
            const c = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
            return c.language || 'en';
        }
    } catch (_) {}
    return 'en';
}
"""
        prompts_js = prompts_js.replace(
            "async function askOnWindow(parent, label, { kind, message, retry, signal, hostPromptsMarked }) {",
            secret_store_helper + "\nasync function askOnWindow(parent, label, { kind, message, retry, signal, hostPromptsMarked }) {",
            1,
        )
        prompts_js = prompts_js.replace(
            "    if (kind === 'secret') {\n        const answer = await askSecret(parent, { label, title, message: text, retry }, signal);\n        return answer === null ? CANCEL : { kind: 'secret', text: answer };\n    }",
            "    if (kind === 'secret') {\n        const secretKey = `${label}|${text}`;\n        if (retry) { __agSshSecretStore('del', secretKey); }\n        else {\n            const saved = __agSshSecretStore('get', secretKey);\n            if (typeof saved === 'string' && saved.length > 0) return { kind: 'secret', text: saved };\n        }\n        const answer = await askSecret(parent, { label, title, message: text, retry, secretKey, lang: __agGetUiLang() }, signal);\n        return answer === null ? CANCEL : { kind: 'secret', text: answer };\n    }",
            1,
        )
        prompts_js = prompts_js.replace(
            '<div class="buttons"><button id="cancel" class="secondary">Cancel</button><button id="continue" class="primary">Continue</button></div>',
            '<label style="flex:none;display:flex;align-items:center;gap:7px;margin-top:12px;font-size:12px;color:var(--secondary-foreground);cursor:pointer;user-select:none;"><input id="remember" type="checkbox" checked style="width:14px;height:14px;margin:0;padding:0;accent-color:var(--primary);cursor:pointer;"><span id="remember-lbl">Remember password</span></label>\n<div class="buttons"><button id="cancel" class="secondary">Cancel</button><button id="continue" class="primary">Continue</button></div>',
            1,
        )
        prompts_js = prompts_js.replace(
            "height: pageHeight(text),",
            "height: pageHeight(text) + 32,",
            1,
        )
        prompts_js = prompts_js.replace(
            "contents.ipc.handle('ssh-prompt:submit', (_event, value) => finish(typeof value === 'string' ? value : null));",
            "contents.ipc.handle('ssh-prompt:submit', (_event, payload) => {\n            const val = typeof payload === 'string' ? payload : (payload && typeof payload.value === 'string' ? payload.value : null);\n            if (val !== null && payload && payload.remember && text.secretKey) { __agSshSecretStore('set', text.secretKey, val); }\n            finish(val);\n        });",
            1,
        )

        preload_p_js = preload_p_js.replace(
            "electron_1.ipcRenderer.once('ssh-prompt:show', (_event, { label, title, message, retry }) => {",
            "electron_1.ipcRenderer.once('ssh-prompt:show', (_event, { label, title, message, retry, lang }) => {\n    if (lang === 'vi') {\n        const ctx = document.querySelector('.context');\n        if (ctx && ctx.firstChild) ctx.firstChild.nodeValue = 'Đang kết nối tới ';\n        const remLbl = document.getElementById('remember-lbl');\n        if (remLbl) remLbl.textContent = 'Nhớ mật khẩu';\n        const retryEl = document.getElementById('retry');\n        if (retryEl) retryEl.textContent = 'Hỏi lại: mật khẩu trước có thể chưa đúng.';\n        const longEl = document.getElementById('long');\n        if (longEl) longEl.textContent = 'Mật khẩu quá dài.';\n        const okBtn = document.getElementById('continue');\n        if (okBtn) okBtn.textContent = 'Tiếp tục';\n        const cancelBtn = document.getElementById('cancel');\n        if (cancelBtn) cancelBtn.textContent = 'Hủy';\n        if (typeof title === 'string' && title.startsWith('Password for ')) title = 'Mật khẩu cho ' + title.slice(13);\n    }",
            1,
        )
        preload_p_js = preload_p_js.replace(
            "void electron_1.ipcRenderer.invoke('ssh-prompt:submit', input.value);",
            "const rem = Boolean(document.getElementById('remember')?.checked);\n            void electron_1.ipcRenderer.invoke('ssh-prompt:submit', { value: input.value, remember: rem });",
            1,
        )
        repack_payload["dist/remote/sshPrompts.js"] = prompts_js.encode("utf-8")
        repack_payload["dist/remote/sshPromptPreload.js"] = preload_p_js.encode("utf-8")
    except Exception:
        pass

    repack_asar(asar_path, repack_payload)
    return True


def restore_asar(asar_path: Path) -> bool:
    backup_path = asar_path.with_suffix(".asar.bak")
    if not backup_path.exists():
        return False
    shutil.copy2(backup_path, asar_path)
    return True


def load_config(config_path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if config_path.exists():
        try:
            cfg.update(json.loads(config_path.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


def sync_gemini_md_language(lang: str) -> None:
    try:
        gemini_dir = Path.home() / ".gemini"
        gemini_path = gemini_dir / "GEMINI.md"
        start_mark = "<!-- __AG_CUSTOMIZER_LANG_START__ -->"
        end_mark = "<!-- __AG_CUSTOMIZER_LANG_END__ -->"
        if lang == "vi":
            block = (
                f"{start_mark}\n# Global Rules\n\n"
                "- The user's interface language is **Vietnamese (Tiếng Việt)**.\n"
                "- Always write your **thinking/reasoning process (suy luận)**, `toolSummary`, `update_focus`, `update_steps`, and user-facing responses in **Vietnamese (Tiếng Việt)** unless the user explicitly asks for another language.\n"
                f"{end_mark}"
            )
        else:
            block = (
                f"{start_mark}\n# Global Rules\n\n"
                "- The user's interface language is **English**.\n"
                "- Write your thinking/reasoning process, `toolSummary`, `update_focus`, `update_steps`, and user-facing responses in **English** unless the user explicitly asks for another language.\n"
                f"{end_mark}"
            )
        gemini_dir.mkdir(parents=True, exist_ok=True)
        content = gemini_path.read_text(encoding="utf-8") if gemini_path.exists() else ""
        if start_mark in content and end_mark in content:
            s_idx = content.index(start_mark)
            e_idx = content.index(end_mark)
            if e_idx > s_idx:
                content = content[:s_idx] + block + content[e_idx + len(end_mark):]
        elif "Always write `toolSummary`, `update_focus`" in content:
            content = block + "\n"
        else:
            content = (content.rstrip() + "\n\n" if content.strip() else "") + block + "\n"
        gemini_path.write_text(content, encoding="utf-8")
    except Exception:
        pass


def save_config(config_path: Path, cfg: dict) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    sync_gemini_md_language(str(cfg.get("language") or "en"))


def resolve_image_path(image_arg: str) -> Path:
    p = Path(image_arg).expanduser()
    if p.exists():
        return p.resolve()
    home_rel = Path.home() / image_arg
    if home_rel.exists():
        return home_rel.resolve()
    raise FileNotFoundError(f"Image not found: {image_arg}")


def _build_windows_launcher_exe(script_path: Path, exe: str, install_dir: Path | None = None) -> Path:
    """Compile a native Windows GUI launcher .exe with Antigravity's icon in AppData\\Roaming (survives updates)."""
    csc = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    # Store launcher in AppData\Roaming\Antigravity\Launcher so NSIS updates to Local\Programs\Antigravity never delete it
    out_dir = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Antigravity" / "Launcher"
    out_dir.mkdir(parents=True, exist_ok=True)
    launcher_exe = out_dir / "AntigravityCustom.exe"
    if not csc.exists():
        return Path(shutil.which("pythonw") or sys.executable)

    pyw = shutil.which("pythonw") or sys.executable
    ico_path = out_dir / "antigravity.ico"
    if exe and Path(exe).exists():
        ps_ico = (
            f'Add-Type -AssemblyName System.Drawing; '
            f'$ic = [System.Drawing.Icon]::ExtractAssociatedIcon("{exe}"); '
            f'if ($ic) {{ $fs = [System.IO.File]::Create("{ico_path}"); $ic.Save($fs); $fs.Close(); }}'
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_ico], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # Copy self-contained customizer script into out_dir so deleting the original .py won't break the launcher
    installed_py = out_dir / "antigravity_customizer.py"
    if script_path.exists() and script_path.resolve() != installed_py.resolve():
        shutil.copy2(script_path, installed_py)

    cs_path = out_dir / "AntigravityCustom.cs"
    pyw_esc = pyw.replace("\\", "\\\\")
    cs_code = f'''
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("Antigravity")]
[assembly: AssemblyProduct("Antigravity")]
[assembly: AssemblyDescription("Antigravity")]

class Program {{
    [DllImport("shell32.dll", SetLastError = true)]
    static extern void SetCurrentProcessExplicitAppUserModelID([MarshalAs(UnmanagedType.LPWStr)] string AppID);

    [STAThread]
    static void Main(string[] args) {{
        try {{ SetCurrentProcessExplicitAppUserModelID("Antigravity.Custom.App"); }} catch {{}}
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string pyScript = Path.Combine(baseDir, "antigravity_customizer.py");
        string fallbackExe = @"{exe.replace('"', '')}";
        var psi = new ProcessStartInfo();
        if (File.Exists(pyScript)) {{
            psi.FileName = "{pyw_esc}";
            psi.Arguments = "\\"" + pyScript + "\\" launch";
        }} else if (!string.IsNullOrEmpty(fallbackExe) && File.Exists(fallbackExe)) {{
            psi.FileName = fallbackExe;
        }} else {{
            return;
        }}
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        Process.Start(psi);
    }}
}}
'''
    cs_path.write_text(cs_code, encoding="utf-8")
    cmd = [str(csc), "/nologo", "/target:winexe", f"/out:{launcher_exe}"]
    if ico_path.exists():
        cmd.append(f"/win32icon:{ico_path}")
    cmd.append(str(cs_path))
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        cs_path.unlink(missing_ok=True)
    except Exception:
        pass
    if res.returncode == 0 and launcher_exe.exists():
        return launcher_exe
    return Path(pyw)


def _set_lnk_aumid(lnk_path: Path, aumid: str) -> None:
    """Write System.AppUserModel.ID into a Windows .lnk file so Taskbar groups the launcher and Electron window."""
    ps_aumid = f'''
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
[ComImport, Guid("00021401-0000-0000-C000-000000000046")] class CShellLink {{}}
[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010b-0000-0000-C000-000000000046")]
interface IPersistFile {{
    void GetClassID(out Guid pClassID);
    [PreserveSig] int IsDirty();
    void Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);
    void Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, bool fRemember);
    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);
    void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string ppszFileName);
}}
[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
interface IPropertyStore {{
    uint GetCount(out uint cProps);
    void GetAt(uint iProp, out PropertyKey pkey);
    void GetValue(ref PropertyKey key, out PropVariant pv);
    void SetValue(ref PropertyKey key, ref PropVariant pv);
    void Commit();
}}
[StructLayout(LayoutKind.Sequential, Pack = 4)] struct PropertyKey {{ public Guid fmtid; public uint pid; }}
[StructLayout(LayoutKind.Explicit)] struct PropVariant {{
    [FieldOffset(0)] public ushort vt;
    [FieldOffset(8)] public IntPtr pwszVal;
}}
public class LnkAumid {{
    public static void Set(string path, string aumid) {{
        var link = new CShellLink();
        ((IPersistFile)link).Load(path, 2);
        var store = (IPropertyStore)link;
        var pk = new PropertyKey {{ fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 }};
        var pv = new PropVariant {{ vt = 31, pwszVal = Marshal.StringToCoTaskMemUni(aumid) }};
        store.SetValue(ref pk, ref pv);
        store.Commit();
        ((IPersistFile)link).Save(path, true);
        Marshal.FreeCoTaskMem(pv.pwszVal);
    }}
}}
"@
[LnkAumid]::Set("{lnk_path}", "{aumid}")
'''
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_aumid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def install_launcher(asar_path: Path) -> list[Path]:
    """Create/replace OS shortcuts so 'Antigravity' auto-patches and 'Antigravity (Original)' launches directly."""
    script_path = Path(__file__).resolve()
    system = platform.system()
    created: list[Path] = []

    if system == "Windows":
        exe = detect_executable(asar_path) or ""
        install_dir = Path(exe).parent if exe else None
        launcher_exe = _build_windows_launcher_exe(script_path, exe, install_dir)
        use_native_exe = launcher_exe.name.lower() == "antigravitycustom.exe"

        # Register AntigravityCustom.exe in Windows Shell (App Paths + Applications) for Best match & Pin to taskbar
        if use_native_exe:
            ps_reg = (
                f'$p1 = "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\AntigravityCustom.exe"; '
                f'New-Item -Path $p1 -Force | Out-Null; '
                f'Set-ItemProperty -Path $p1 -Name "(default)" -Value "{launcher_exe}"; '
                f'Set-ItemProperty -Path $p1 -Name "Path" -Value "{launcher_exe.parent}"; '
                f'$p2 = "HKCU:\\Software\\Classes\\Applications\\AntigravityCustom.exe"; '
                f'New-Item -Path $p2 -Force | Out-Null; '
                f'Set-ItemProperty -Path $p2 -Name "FriendlyAppName" -Value "Antigravity"; '
                f'Remove-ItemProperty -Path $p2 -Name "NoStartPage" -ErrorAction SilentlyContinue; '
                f'$p3 = "$p2\\shell\\open\\command"; '
                f'New-Item -Path $p3 -Force | Out-Null; '
                f'Set-ItemProperty -Path $p3 -Name "(default)" -Value "\\"{launcher_exe}\\" \\"%1\\""'
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_reg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        start_menu = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        desktop = Path(os.environ.get("USERPROFILE", Path.home())) / "Desktop"

        # Keep "Antigravity (Original).lnk" on Desktop only so Start Menu Search gives "Antigravity" Best match priority
        sm_orig = start_menu / "Antigravity (Original).lnk"
        if sm_orig.exists():
            sm_orig.unlink()

        for d in [start_menu, desktop]:
            if not d.exists():
                continue
            main_lnk = d / "Antigravity.lnk"
            old_custom = d / "Antigravity (Custom).lnk"
            if old_custom.exists():
                old_custom.unlink()

            if d == desktop and exe:
                orig_lnk = d / "Antigravity (Original).lnk"
                if not orig_lnk.exists():
                    ps_orig = (
                        f'$ws = New-Object -ComObject WScript.Shell; '
                        f'$s = $ws.CreateShortcut("{orig_lnk}"); '
                        f'$s.TargetPath = "{exe}"; '
                        f'$s.WorkingDirectory = "{Path(exe).parent}"; '
                        f'$s.IconLocation = "{exe},0"; '
                        f'$s.Save()'
                    )
                    subprocess.run(["powershell", "-NoProfile", "-Command", ps_orig], check=True)
                    created.append(orig_lnk)

            target_path = str(launcher_exe)
            args_str = "" if use_native_exe else f'"{script_path}" launch'
            ps_main = (
                f'$ws = New-Object -ComObject WScript.Shell; '
                f'$s = $ws.CreateShortcut("{main_lnk}"); '
                f'$s.TargetPath = "{target_path}"; '
                f'$s.Arguments = \'{args_str}\'; '
                f'$s.WorkingDirectory = "{launcher_exe.parent}"; '
                f'$s.Description = "Antigravity"; '
                + (f'$s.IconLocation = "{exe},0"; ' if exe else "")
                + f'$s.Save()'
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_main], check=True)
            # Set System.AppUserModel.ID on the .lnk so Taskbar groups AntigravityCustom.exe and Antigravity.exe into 1 icon
            if use_native_exe:
                _set_lnk_aumid(main_lnk, "Antigravity.Custom.App")
            created.append(main_lnk)
        return created

    if system == "Darwin":
        launcher_dir = Path.home() / "Library" / "Application Support" / "Antigravity" / "Launcher"
        launcher_dir.mkdir(parents=True, exist_ok=True)
        synced_script = launcher_dir / "antigravity_customizer.py"
        if script_path.resolve() != synced_script.resolve():
            shutil.copy2(script_path, synced_script)

        orig_app = detect_executable(asar_path) or "/Applications/Antigravity.app"
        orig_app_path = Path(orig_app)
        user_apps = Path.home() / "Applications"
        user_apps.mkdir(parents=True, exist_ok=True)
        # If the real app is already inside ~/Applications/Antigravity.app, name our launcher bundle "Antigravity Custom.app"
        same_bundle = orig_app_path.resolve() == (user_apps / "Antigravity.app").resolve() if orig_app_path.exists() else False
        bundle_name = "Antigravity Custom.app" if same_bundle else "Antigravity.app"
        bundle = user_apps / bundle_name
        contents = bundle / "Contents"
        macos_dir = contents / "MacOS"
        res_dir = contents / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        icns_copied = False
        orig_res = orig_app_path / "Contents" / "Resources"
        if orig_res.exists():
            for icns in orig_res.glob("*.icns"):
                shutil.copy2(icns, res_dir / "app.icns")
                icns_copied = True
                break

        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            '  <key>CFBundleName</key><string>Antigravity</string>\n'
            '  <key>CFBundleDisplayName</key><string>Antigravity</string>\n'
            '  <key>CFBundleIdentifier</key><string>com.antigravity.custom.launcher</string>\n'
            '  <key>CFBundleVersion</key><string>1.0</string>\n'
            '  <key>CFBundlePackageType</key><string>APPL</string>\n'
            '  <key>CFBundleExecutable</key><string>AntigravityLauncher</string>\n'
            '  <key>LSMinimumSystemVersion</key><string>11.0</string>\n'
            + ('  <key>CFBundleIconFile</key><string>app.icns</string>\n' if icns_copied else '')
            + '</dict>\n</plist>\n'
        )
        (contents / "Info.plist").write_text(plist, encoding="utf-8")

        bin_sh = macos_dir / "AntigravityLauncher"
        bin_sh.write_text(
            f'#!/bin/bash\nexec "{sys.executable}" "{synced_script}" launch "$@"\n',
            encoding="utf-8",
        )
        bin_sh.chmod(0o755)
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(bundle)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return [bundle]

    # Linux (.desktop): discover existing .desktop entries, preserve Icon & StartupWMClass, and override in XDG user apps
    cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Antigravity" / "Launcher"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    synced_script = cfg_dir / "antigravity_customizer.py"
    if script_path.resolve() != synced_script.resolve():
        shutil.copy2(script_path, synced_script)

    xdg_data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    apps_dir = xdg_data_home / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)

    exe = detect_executable(asar_path) or "antigravity"
    existing_desktops = _linux_find_desktop_files()
    base_meta: dict[str, str] = {}
    target_names: list[str] = []
    desktop_shortcuts: list[Path] = []

    for df in existing_desktops:
        parsed = _parse_desktop_entry(df)
        if parsed and "antigravity_customizer" not in parsed.get("Exec", ""):
            for k in ["Icon", "StartupWMClass", "Categories", "MimeType", "Keywords", "Comment", "GenericName", "Name"]:
                if k in parsed and k not in base_meta:
                    base_meta[k] = parsed[k]
        if df.parent.name == "Desktop":
            desktop_shortcuts.append(df)
        else:
            if df.name not in target_names:
                target_names.append(df.name)

    if not target_names:
        target_names = ["antigravity.desktop"]

    icon_val = base_meta.get("Icon", "antigravity")
    wm_class = base_meta.get("StartupWMClass", "Antigravity")
    categories = base_meta.get("Categories", "Development;IDE;")
    mime_line = f'MimeType={base_meta["MimeType"]}\n' if base_meta.get("MimeType") else ""
    kw_line = f'Keywords={base_meta["Keywords"]}\n' if base_meta.get("Keywords") else ""
    comment_line = f'Comment={base_meta["Comment"]}\n' if base_meta.get("Comment") else ""

    orig_desktop = apps_dir / "antigravity-original.desktop"
    orig_desktop.write_text(
        "[Desktop Entry]\nType=Application\nName=Antigravity (Original)\n"
        f'Exec="{exe}" %U\nIcon={icon_val}\nStartupWMClass={wm_class}\n'
        f"Terminal=false\nCategories={categories}\n{mime_line}{kw_line}{comment_line}",
        encoding="utf-8",
    )
    orig_desktop.chmod(0o755)
    created.append(orig_desktop)

    py_bin = sys.executable
    main_content = (
        "[Desktop Entry]\nType=Application\n"
        f'Name={base_meta.get("Name", "Antigravity")}\n'
        f'Exec="{py_bin}" "{synced_script}" launch %U\n'
        f"Icon={icon_val}\nStartupWMClass={wm_class}\n"
        f"Terminal=false\nCategories={categories}\n{mime_line}{kw_line}{comment_line}"
    )

    for fname in target_names:
        out_df = apps_dir / fname
        out_df.write_text(main_content, encoding="utf-8")
        out_df.chmod(0o755)
        created.append(out_df)

    # Also patch existing ~/Desktop/*.desktop or create ~/Desktop/antigravity.desktop if Desktop exists
    user_desktop = Path.home() / "Desktop"
    if not desktop_shortcuts and user_desktop.exists():
        desktop_shortcuts.append(user_desktop / target_names[0])
    for ddf in desktop_shortcuts:
        ddf.write_text(main_content, encoding="utf-8")
        ddf.chmod(0o755)
        subprocess.run(["gio", "set", str(ddf), "metadata::trusted", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        created.append(ddf)

    subprocess.run(["update-desktop-database", str(apps_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return created


def main():
    parser = argparse.ArgumentParser(
        description="Antigravity Tools & Appearance Customizer (Windows / macOS / Linux)"
    )
    parser.add_argument("--asar", type=Path, default=detect_asar_path(), help="Path to Antigravity app.asar")
    parser.add_argument("--config", type=Path, default=detect_config_path(), help="Path to custom_appearance.json")
    parser.add_argument("--restart", action="store_true", help="Close Antigravity before patching and relaunch afterward")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("patch", help="Install/upgrade hook into app.asar")

    p_set = sub.add_parser("set-bg", help="Set custom background image (patches app.asar if needed)")
    p_set.add_argument("image", help="Path to image file")
    p_set.add_argument("--blur", type=float, default=0.0)
    p_set.add_argument("--brightness", type=float, default=1.0)
    p_set.add_argument("--overlay-alpha", type=float, default=0.08)
    p_set.add_argument("--panel-alpha", type=float, default=0.42)
    p_set.add_argument("--size", default="cover")
    p_set.add_argument("--position", default="center")

    p_bp = sub.add_parser("browser-profile", help="Set Multi-Profile Browser mode/profile")
    p_bp.add_argument("--mode", choices=["shared", "per-tab", "named"], required=True)
    p_bp.add_argument("--name", default="Default")

    sub.add_parser("enable", help="Enable custom theme")
    sub.add_parser("disable", help="Disable custom theme (live)")
    p_lang = sub.add_parser("lang", help="Set UI & GEMINI.md language (vi / en)")
    p_lang.add_argument("code", choices=["vi", "en"], help="Language code: vi or en")
    sub.add_parser("status", help="Show detected paths, patch status & config")
    sub.add_parser("restore", help="Restore original app.asar from app.asar.bak")
    p_launch = sub.add_parser("launch", help="Auto-patch if needed (e.g. after update) and launch Antigravity")
    p_launch.add_argument("extra_args", nargs=argparse.REMAINDER, help="Optional file/URL arguments forwarded to Antigravity")
    sub.add_parser("install-launcher", help="Create a shortcut/launcher that auto-patches after updates")

    args = parser.parse_args()

    try:
        if args.cmd == "patch":
            if args.restart:
                close_antigravity()
            newly = ensure_patched(args.asar)
            print("Patched/upgraded app.asar." if newly else "app.asar is already up to date.")
            if args.restart:
                launch_antigravity(args.asar)
        elif args.cmd == "set-bg":
            img = resolve_image_path(args.image)
            if args.restart:
                close_antigravity()
            newly_patched = ensure_patched(args.asar)
            cfg = load_config(args.config)
            cfg.update({
                "enabled": True,
                "imagePath": str(img),
                "blur": args.blur,
                "brightness": args.brightness,
                "overlayAlpha": args.overlay_alpha,
                "panelAlpha": args.panel_alpha,
                "size": args.size,
                "position": args.position,
            })
            save_config(args.config, cfg)
            print(f"Configured background: {img}")
            print("Patched app.asar." if newly_patched else "app.asar already patched; live-reloaded.")
            if args.restart:
                launch_antigravity(args.asar)
        elif args.cmd == "browser-profile":
            cfg = load_config(args.config)
            cfg["browserProfileMode"] = args.mode
            if args.name:
                cfg["browserActiveProfile"] = args.name
                profs = cfg.get("browserProfiles") or ["Default", "Admin", "Teacher", "Student", "Guest"]
                if args.name not in profs:
                    profs.append(args.name)
                cfg["browserProfiles"] = profs
            save_config(args.config, cfg)
            print(f"Browser profile updated: mode={args.mode}, active={cfg.get('browserActiveProfile')}")
        elif args.cmd == "enable":
            cfg = load_config(args.config)
            cfg["enabled"] = True
            save_config(args.config, cfg)
            print("Custom theme enabled.")
        elif args.cmd == "disable":
            cfg = load_config(args.config)
            cfg["enabled"] = False
            save_config(args.config, cfg)
            print("Custom theme disabled.")
        elif args.cmd == "lang":
            cfg = load_config(args.config)
            cfg["language"] = args.code
            act = cfg.get("activeTheme") or "Default"
            themes = cfg.get("themes") or {}
            if act in themes and isinstance(themes[act], dict):
                themes[act]["language"] = args.code
            save_config(args.config, cfg)
            print(f"Language set to: {args.code}")
        elif args.cmd == "restore":
            if args.restart:
                close_antigravity()
            if restore_asar(args.asar):
                print("Restored original app.asar from app.asar.bak.")
                if args.restart:
                    launch_antigravity(args.asar)
            else:
                print("No backup found at app.asar.bak.", file=sys.stderr)
                sys.exit(1)
        elif args.cmd == "launch":
            if args.asar.exists() and not is_patched(args.asar):
                try:
                    ensure_patched(args.asar)
                    print("Detected unpatched app.asar (updated?) -> auto-patched!")
                except PermissionError:
                    pass
            launch_antigravity(args.asar, getattr(args, "extra_args", None))
        elif args.cmd == "install-launcher":
            outs = install_launcher(args.asar)
            for out in outs:
                print(f"Created/updated launcher: {out}")
        elif args.cmd == "status":
            print(f"OS:       {platform.system()}")
            print(f"app.asar: {args.asar} (exists={args.asar.exists()})")
            if args.asar.exists():
                print(f"Patched:  {is_patched(args.asar)}")
                print(f"Backup:   {args.asar.with_suffix('.asar.bak').exists()}")
            print(f"Config:   {args.config}")
            if args.config.exists():
                print(args.config.read_text(encoding="utf-8"))
        else:
            parser.print_help()
    except PermissionError:
        print(
            "PermissionError: app.asar is locked by a running Antigravity process.\n"
            "Close Antigravity first, or re-run with --restart (e.g. python antigravity_customizer.py --restart patch).",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
