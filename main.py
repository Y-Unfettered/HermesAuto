from __future__ import annotations

import ctypes
import json
import locale
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk

try:
    import winreg
except ImportError:  # pragma: no cover - Windows only
    winreg = None


APP_NAME = "Hermes Agent 中文助手"
APP_VERSION = "V1.0"
APP_AUTHOR = "青墨荀"
CONFIG_FILENAME = "installer-config.json"
TEMPLATE_FILENAME = "installer-config.template.json"
DEFAULT_DISTRO_HINT = "Ubuntu"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
HERMES_INSTALL_URL = "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh"
HERMES_TARBALL_URL = "https://codeload.github.com/NousResearch/hermes-agent/tar.gz/refs/heads/main"
HERMES_CONFIG_DIR = ".hermes"
HERMES_CONFIG_FILENAME = "config.yaml"
HERMES_ENV_FILENAME = ".env"
LOCAL_WSL_MSI_GLOB = "wsl*.msi"
LOCAL_WSL_DISTRO_GLOB = "*.wsl"
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SYS_ENCODING = locale.getpreferredencoding(False) or "utf-8"
PAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("install", "安装配置"),
    ("channels", "消息渠道"),
    ("usage", "日常使用"),
)
THEME_LABELS = {
    "light": "浅色模式",
    "dark": "深色模式",
}
THEME_BY_LABEL = {label: key for key, label in THEME_LABELS.items()}
THEME_PALETTES = {
    "light": {
        "bg": "#F2F7FC",
        "surface": "#FFFFFF",
        "surface_alt": "#EAF2FB",
        "text": "#10273D",
        "muted": "#5C7893",
        "accent": "#1F8FFF",
        "accent_active": "#0E7AE4",
        "border": "#C9D9EA",
        "input_bg": "#F7FBFF",
        "button_bg": "#E9F3FF",
        "button_active": "#D8EAFF",
        "log_bg": "#F6FAFE",
        "log_fg": "#15324A",
    },
    "dark": {
        "bg": "#08111C",
        "surface": "#0E1A2B",
        "surface_alt": "#142438",
        "text": "#E7F1FB",
        "muted": "#8DA7C2",
        "accent": "#4DB4FF",
        "accent_active": "#2E9BEA",
        "border": "#22384F",
        "input_bg": "#132237",
        "button_bg": "#17304A",
        "button_active": "#214160",
        "log_bg": "#07111C",
        "log_fg": "#D8E8F8",
    },
}


@dataclass
class HermesPreset:
    distro_name: str = DEFAULT_DISTRO_HINT
    provider_type: str = "openrouter"
    model_id: str = ""
    base_url: str = DEFAULT_OPENROUTER_BASE_URL
    api_key: str = ""


def bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resolve_command(*names: str) -> str:
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    windows_dir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    system32 = Path(windows_dir) / "System32"
    for name in names:
        candidate = system32 / name
        if candidate.exists():
            return str(candidate)
    return ""


def command_encoding(command: list[str]) -> str:
    if not command:
        return SYS_ENCODING
    executable = Path(command[0]).name.lower()
    if executable in {"wsl", "wsl.exe"}:
        return "utf-16-le"
    return SYS_ENCODING


def is_wsl_command(command: list[str]) -> bool:
    if not command:
        return False
    return Path(command[0]).name.lower() in {"wsl", "wsl.exe"}


def is_wsl_distro_exec(command: list[str]) -> bool:
    if not is_wsl_command(command):
        return False
    return "--" in command and any(arg in command for arg in ("-d", "--distribution"))


def is_ignorable_wsl_notice(line: str) -> bool:
    lowered = line.strip().lower()
    return (
        lowered.startswith("wsl:")
        and "localhost" in lowered
        and "nat" in lowered
    )


def decode_wsl_distro_output(raw: bytes) -> str:
    if not raw:
        return ""

    parts: list[str] = []
    remaining = raw

    while remaining.startswith(b"w\x00s\x00l\x00:\x00"):
        line_end = remaining.find(b"\r\x00\n\x00")
        if line_end == -1:
            break
        notice_chunk = remaining[: line_end + 4]
        parts.append(notice_chunk.decode("utf-16-le", errors="replace"))
        remaining = remaining[line_end + 4 :]

    if remaining:
        cleaned = remaining.replace(b"\x00", b"")
        try:
            parts.append(cleaned.decode("utf-8", errors="replace"))
        except LookupError:
            parts.append(cleaned.decode(SYS_ENCODING, errors="replace"))

    merged = "".join(parts)
    filtered_lines = [line for line in merged.splitlines() if not is_ignorable_wsl_notice(line)]
    if not filtered_lines:
        return ""
    return "\n".join(filtered_lines).strip()


def detect_preferred_theme() -> str:
    if winreg is None:
        return "light"
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if int(value) else "dark"
    except OSError:
        return "light"


def run_capture(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    timeout: float | None = None,
) -> tuple[int, str]:
    if is_wsl_distro_exec(command):
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                cwd=cwd,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
            return completed.returncode, decode_wsl_distro_output(completed.stdout or b"")
        except subprocess.TimeoutExpired as exc:
            partial_output = exc.stdout if exc.stdout is not None else exc.output
            partial_bytes = partial_output if isinstance(partial_output, bytes) else (partial_output or "").encode("utf-8", errors="replace")
            message = decode_wsl_distro_output(partial_bytes).strip()
            if message:
                message = f"{message}\n"
            message += f"[timeout] {subprocess.list2cmdline(command)} exceeded {timeout} seconds"
            return 124, message

    encoding = command_encoding(command)
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding=encoding,
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return completed.returncode, completed.stdout or ""
    except subprocess.TimeoutExpired as exc:
        partial_output = exc.stdout if exc.stdout is not None else exc.output
        if isinstance(partial_output, bytes):
            partial_text = partial_output.decode(encoding, errors="replace")
        else:
            partial_text = partial_output or ""
        message = partial_text.strip()
        if message:
            message = f"{message}\n"
        message += f"[timeout] {subprocess.list2cmdline(command)} exceeded {timeout} seconds"
        return 124, message


def run_stream(
    command: list[str],
    logger,
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    timeout: float | None = None,
) -> str:
    logger(f"$ {subprocess.list2cmdline(command)}")
    if is_wsl_distro_exec(command):
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            creationflags=CREATE_NO_WINDOW,
        )
        output_parts: list[str] = []
        start_time = time.time()
        assert process.stdout is not None
        for raw_line in iter(process.stdout.readline, b""):
            line = decode_wsl_distro_output(raw_line).rstrip("\r\n")
            if line:
                output_parts.append(line)
                logger(line)
            if timeout is not None and (time.time() - start_time) > timeout:
                process.kill()
                raise RuntimeError("命令执行超时。")
        process.wait()
        output = "\n".join(output_parts)
        if process.returncode != 0:
            raise RuntimeError(f"命令失败，退出码 {process.returncode}")
        return output

    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding=command_encoding(command),
        errors="replace",
        env=env,
        cwd=cwd,
        creationflags=CREATE_NO_WINDOW,
    )
    output_parts: list[str] = []
    start_time = time.time()
    assert process.stdout is not None
    for raw_line in iter(process.stdout.readline, ""):
        line = raw_line.rstrip("\r\n")
        if line:
            output_parts.append(line)
            logger(line)
        if timeout is not None and (time.time() - start_time) > timeout:
            process.kill()
            raise RuntimeError("命令执行超时。")
    process.wait()
    output = "\n".join(output_parts)
    if process.returncode != 0:
        raise RuntimeError(f"命令失败，退出码 {process.returncode}")
    return output


def redact_api_key(value: str) -> str:
    value = value.strip()
    if not value:
        return "(空)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}{'*' * (len(value) - 8)}{value[-4:]}"


def parse_version_from_text(text: str) -> str:
    match = re.search(r"(\d+\.\d+(?:\.\d+)*)", text)
    return match.group(1) if match else "未知"


def parse_version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"(\d+(?:\.\d+)+)", text)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def match_distro_name(items: list[str], expected: str) -> str:
    expected_key = expected.strip().lower()
    normalized = [item.strip() for item in items if item.strip()]
    for item in normalized:
        if item.lower() == expected_key:
            return item
    prefix_matches = [item for item in normalized if item.lower().startswith(expected_key)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    contains_matches = [item for item in normalized if expected_key and expected_key in item.lower()]
    if len(contains_matches) == 1:
        return contains_matches[0]
    return ""


def quote_yaml(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def first_nonempty_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def infer_offline_distro_name(package_path: Path, fallback: str) -> str:
    fallback = fallback.strip() or DEFAULT_DISTRO_HINT
    match = re.search(r"ubuntu[-_]?(\d+\.\d+)", package_path.stem.lower())
    if match:
        return f"Ubuntu-{match.group(1)}"
    return fallback


def safe_path_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
    return cleaned.strip(".-") or "HermesUbuntu"


class InstallerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.base_dir = bundle_dir()
        self.config_path = self.base_dir / CONFIG_FILENAME
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.is_running = False
        self.action_buttons: list[ttk.Button] = []
        self.page_frames: dict[str, ttk.Frame] = {}
        self.page_buttons: dict[str, ttk.Button] = {}
        self.current_page_key = PAGE_LABELS[0][0]

        self.theme_mode_var = tk.StringVar(value=THEME_LABELS[detect_preferred_theme()])
        self.distro_name_var = tk.StringVar(value=DEFAULT_DISTRO_HINT)
        self.provider_type_var = tk.StringVar(value="openrouter")
        self.model_id_var = tk.StringVar()
        self.base_url_var = tk.StringVar(value=DEFAULT_OPENROUTER_BASE_URL)
        self.api_key_var = tk.StringVar()
        self.package_hint_var = tk.StringVar(value="离线安装包：未检测")
        self.status_vars = {
            "wsl": tk.StringVar(value="未检测"),
            "distro": tk.StringVar(value="未检测"),
            "git": tk.StringVar(value="未检测"),
            "hermes": tk.StringVar(value="未检测"),
            "config": tk.StringVar(value="未检测"),
            "feishu": tk.StringVar(value="未检测"),
            "weixin": tk.StringVar(value="未检测"),
        }

        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.geometry("1060x940")
        self.root.minsize(1040, 920)
        self.style = ttk.Style(self.root)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass

        self.build_ui()
        self.load_template_defaults()
        self.load_saved_config()
        self.refresh_package_hint()
        self.refresh_statuses()
        self.apply_theme(THEME_BY_LABEL.get(self.theme_mode_var.get(), "light"))
        self.root.after(120, self.flush_logs)

    def build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=14, style="App.TFrame")
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)

        hero = ttk.Frame(main, style="Hero.TFrame", padding=(18, 14))
        hero.grid(row=0, column=0, sticky="we")
        hero.columnconfigure(0, weight=1)
        hero.columnconfigure(1, weight=0)

        brand_frame = ttk.Frame(hero, style="Hero.TFrame")
        brand_frame.grid(row=0, column=0, sticky="w")

        ttk.Label(
            brand_frame,
            text=f"◉ {APP_NAME} {APP_VERSION}",
            style="HeroTitle.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            brand_frame,
            text=(
                f"全网同名作者：{APP_AUTHOR} | 有问题欢迎在抖音、微信公众号交流 | 这个工具主要送给朋友使用，也欢迎你拿去体验。\n"
                "按 Hermes 官方文档走 WSL2 + Ubuntu 路线，优先使用本目录中的离线 WSL / Ubuntu 安装包，再进入 WSL 内安装 Hermes。"
            ),
            style="HeroSub.TLabel",
            wraplength=790,
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))

        mode_card = ttk.LabelFrame(hero, text="界面模式", padding=10, style="Toolbar.TLabelframe")
        mode_card.grid(row=0, column=1, sticky="e", padx=(16, 0))
        ttk.Label(mode_card, text="主题", style="Toolbar.TLabel").grid(row=0, column=0, sticky="w")
        theme_combo = ttk.Combobox(
            mode_card,
            textvariable=self.theme_mode_var,
            values=list(THEME_LABELS.values()),
            state="readonly",
            width=10,
            style="Theme.TCombobox",
        )
        theme_combo.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        theme_combo.bind("<<ComboboxSelected>>", self.on_theme_selected)

        nav_frame = ttk.Frame(main, style="App.TFrame")
        nav_frame.grid(row=1, column=0, sticky="we", pady=(12, 0))
        for col, (key, label) in enumerate(PAGE_LABELS):
            button = ttk.Button(
                nav_frame,
                text=label,
                command=lambda value=key: self.show_page(value),
                style="Nav.TButton",
                width=18,
            )
            button.grid(row=0, column=col, padx=(0, 8))
            self.page_buttons[key] = button

        content_frame = ttk.Frame(main, style="App.TFrame")
        content_frame.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        content_frame.columnconfigure(0, weight=1)
        content_frame.rowconfigure(0, weight=1)

        install_page = ttk.Frame(content_frame, style="Card.TFrame", padding=16)
        channels_page = ttk.Frame(content_frame, style="Card.TFrame", padding=16)
        usage_page = ttk.Frame(content_frame, style="Card.TFrame", padding=16)
        self.page_frames["install"] = install_page
        self.page_frames["channels"] = channels_page
        self.page_frames["usage"] = usage_page
        for frame in self.page_frames.values():
            frame.grid(row=0, column=0, sticky="nsew")
            frame.columnconfigure(0, weight=1)

        self.build_install_page(install_page)
        self.build_channels_page(channels_page)
        self.build_usage_page(usage_page)
        self.show_page(self.current_page_key)

        log_frame = ttk.LabelFrame(main, text="实时日志", padding=12, style="Section.TLabelframe")
        log_frame.grid(row=3, column=0, sticky="nsew", pady=(12, 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_frame,
            height=16,
            wrap="word",
            relief="flat",
            padx=12,
            pady=12,
        )
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(state=tk.DISABLED)

    def build_install_page(self, parent: ttk.Frame) -> None:
        action_frame = ttk.Frame(parent, style="Card.TFrame")
        action_frame.grid(row=0, column=0, sticky="we")
        self.save_button = ttk.Button(action_frame, text="保存预设", command=self.save_preset)
        self.save_button.grid(row=0, column=0, padx=(0, 8))
        self.detect_button = ttk.Button(action_frame, text="刷新检测", command=self.refresh_statuses)
        self.detect_button.grid(row=0, column=1, padx=(0, 8))
        self.start_button = ttk.Button(action_frame, text="开始一键安装", command=self.start_install, style="Primary.TButton")
        self.start_button.grid(row=0, column=2)

        body_frame = ttk.Frame(parent, style="Card.TFrame")
        body_frame.grid(row=1, column=0, sticky="nsew", pady=(16, 0))
        body_frame.columnconfigure(0, weight=4, uniform="install")
        body_frame.columnconfigure(1, weight=6, uniform="install")
        body_frame.rowconfigure(0, weight=1)

        status_frame = ttk.LabelFrame(body_frame, text="当前环境检测", padding=12, style="Section.TLabelframe")
        status_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        status_frame.columnconfigure(1, weight=1)
        self.add_status_row(status_frame, 0, "WSL")
        self.add_status_row(status_frame, 1, "Distro")
        self.add_status_row(status_frame, 2, "Git")
        self.add_status_row(status_frame, 3, "Hermes")
        self.add_status_row(status_frame, 4, "Config")

        ttk.Label(
            status_frame,
            textvariable=self.package_hint_var,
            style="Status.TLabel",
            wraplength=320,
            justify="left",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))

        ttk.Label(
            status_frame,
            text=(
                "安装路径：先处理 Windows 侧的 WSL / Ubuntu，"
                "再进入 WSL 内安装 Hermes。默认落在 root 的 ~/.hermes 目录。"
            ),
            style="Muted.TLabel",
            wraplength=320,
            justify="left",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))

        config_frame = ttk.LabelFrame(body_frame, text="Hermes 模型预配置", padding=12, style="Section.TLabelframe")
        config_frame.grid(row=0, column=1, sticky="nsew")
        config_frame.columnconfigure(1, weight=1)
        config_frame.columnconfigure(3, weight=1)

        ttk.Label(config_frame, text="目标发行版").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(config_frame, textvariable=self.distro_name_var).grid(row=0, column=1, sticky="ew", padx=(8, 16), pady=6)
        ttk.Label(config_frame, text="Provider").grid(row=0, column=2, sticky="w", pady=6)
        provider_wrap = ttk.Frame(config_frame, style="Card.TFrame")
        provider_wrap.grid(row=0, column=3, sticky="w", padx=(8, 0), pady=6)
        ttk.Radiobutton(
            provider_wrap,
            text="OpenRouter（推荐）",
            variable=self.provider_type_var,
            value="openrouter",
            command=self.on_provider_changed,
        ).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            provider_wrap,
            text="自定义 OpenAI 兼容接口",
            variable=self.provider_type_var,
            value="custom",
            command=self.on_provider_changed,
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))

        ttk.Label(config_frame, text="模型 ID").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(config_frame, textvariable=self.model_id_var).grid(
            row=1,
            column=1,
            columnspan=3,
            sticky="ew",
            padx=(8, 0),
            pady=6,
        )

        ttk.Label(config_frame, text="Base URL").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(config_frame, textvariable=self.base_url_var).grid(row=2, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=6)

        ttk.Label(config_frame, text="API Key").grid(row=3, column=0, sticky="w", pady=6)
        ttk.Entry(config_frame, textvariable=self.api_key_var, show="*").grid(
            row=3,
            column=1,
            columnspan=3,
            sticky="ew",
            padx=(8, 0),
            pady=6,
        )

        ttk.Label(
            config_frame,
            text=(
                "Provider 说明：OpenRouter 默认使用 https://openrouter.ai/api/v1；"
                "如果切到自定义模式，请填写兼容 OpenAI 的 Base URL。"
            ),
            style="Muted.TLabel",
            wraplength=560,
            justify="left",
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(10, 0))

        ttk.Label(
            config_frame,
            text=(
                "当前版本默认在 WSL 的 root 环境中安装 Hermes，"
                "这样可以避开首次设置 Linux 用户密码和 sudo 交互。"
            ),
            style="Muted.TLabel",
            wraplength=560,
            justify="left",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(10, 0))

    def build_usage_page(self, parent: ttk.Frame) -> None:
        usage_frame = ttk.LabelFrame(parent, text="常用入口", padding=12, style="Section.TLabelframe")
        usage_frame.grid(row=0, column=0, sticky="we")
        usage_frame.columnconfigure(0, weight=1)
        usage_frame.columnconfigure(1, weight=1)

        open_button = ttk.Button(usage_frame, text="打开 Hermes 终端", command=self.open_hermes_terminal_clicked)
        open_button.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=6)
        self.register_action_button(open_button)

        gateway_button = ttk.Button(usage_frame, text="启动 Gateway", command=self.run_gateway_clicked)
        gateway_button.grid(row=0, column=1, sticky="ew", pady=6)
        self.register_action_button(gateway_button)

        doctor_button = ttk.Button(usage_frame, text="运行 hermes doctor", command=self.run_doctor_clicked)
        doctor_button.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=6)
        self.register_action_button(doctor_button)

        status_button = ttk.Button(usage_frame, text="查看 Hermes 状态", command=self.run_status_clicked)
        status_button.grid(row=1, column=1, sticky="ew", pady=6)
        self.register_action_button(status_button)

        config_button = ttk.Button(usage_frame, text="打开配置目录", command=self.open_config_dir_clicked)
        config_button.grid(row=2, column=0, columnspan=2, sticky="ew", pady=6)
        self.register_action_button(config_button)

        help_frame = ttk.LabelFrame(parent, text="使用说明", padding=12, style="Section.TLabelframe")
        help_frame.grid(row=1, column=0, sticky="we", pady=(16, 0))
        ttk.Label(
            help_frame,
            text=(
                "1. 先在“安装配置”页填好模型信息并完成安装。\n"
                "2. 需要接入飞书或微信时，到“消息渠道”页完成配置。\n"
                "3. 日常使用时，点“打开 Hermes 终端”直接进入 WSL 内的 Hermes 环境。\n"
                "4. 需要开启 Gateway 时，按 Hermes 官方文档使用“启动 Gateway”按钮，它会执行 hermes gateway run。\n"
                "5. 如果想排查问题，先点“运行 hermes doctor”，底部会显示完整日志。"
            ),
            wraplength=920,
            justify="left",
        ).grid(row=0, column=0, sticky="w")

    def build_channels_page(self, parent: ttk.Frame) -> None:
        intro_frame = ttk.LabelFrame(parent, text="消息渠道说明", padding=12, style="Section.TLabelframe")
        intro_frame.grid(row=0, column=0, sticky="we")
        ttk.Label(
            intro_frame,
            text=(
                "Hermes 官方原生支持 Feishu/Lark 和 Weixin。这里提供中文入口，"
                "直接拉起对应配置流程。配置完成后，如果 Gateway 已经开着，记得重启一次让新渠道生效。"
            ),
            style="Muted.TLabel",
            wraplength=920,
            justify="left",
        ).grid(row=0, column=0, sticky="w")

        body_frame = ttk.Frame(parent, style="Card.TFrame")
        body_frame.grid(row=1, column=0, sticky="nsew", pady=(16, 0))
        body_frame.columnconfigure(0, weight=1, uniform="channels")
        body_frame.columnconfigure(1, weight=1, uniform="channels")

        feishu_frame = ttk.LabelFrame(body_frame, text="飞书 / Lark", padding=12, style="Section.TLabelframe")
        feishu_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        feishu_frame.columnconfigure(0, weight=1)
        ttk.Label(
            feishu_frame,
            textvariable=self.status_vars["feishu"],
            style="Status.TLabel",
            wraplength=380,
            justify="left",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            feishu_frame,
            text=(
                "适合飞书和国际版 Lark。官方流程支持扫码自动创建机器人，"
                "也支持手动填写 App ID / App Secret。"
            ),
            style="Muted.TLabel",
            wraplength=380,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(10, 0))
        feishu_button = ttk.Button(feishu_frame, text="配置飞书 / Lark", command=self.run_feishu_setup_clicked, style="Primary.TButton")
        feishu_button.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        self.register_action_button(feishu_button)

        weixin_frame = ttk.LabelFrame(body_frame, text="微信 / Weixin", padding=12, style="Section.TLabelframe")
        weixin_frame.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        weixin_frame.columnconfigure(0, weight=1)
        ttk.Label(
            weixin_frame,
            textvariable=self.status_vars["weixin"],
            style="Status.TLabel",
            wraplength=380,
            justify="left",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            weixin_frame,
            text=(
                "这里接的是 Hermes 官方支持的个人微信 Weixin 通道。"
                "流程会在终端里发起二维码登录，并把账号信息保存到 ~/.hermes/.env。"
            ),
            style="Muted.TLabel",
            wraplength=380,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(10, 0))
        weixin_button = ttk.Button(weixin_frame, text="配置微信 / Weixin", command=self.run_weixin_setup_clicked, style="Primary.TButton")
        weixin_button.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        self.register_action_button(weixin_button)

        actions_frame = ttk.LabelFrame(parent, text="辅助入口", padding=12, style="Section.TLabelframe")
        actions_frame.grid(row=2, column=0, sticky="we", pady=(16, 0))
        actions_frame.columnconfigure(0, weight=1)
        actions_frame.columnconfigure(1, weight=1)

        gateway_setup_button = ttk.Button(actions_frame, text="打开消息渠道总向导", command=self.run_gateway_setup_clicked)
        gateway_setup_button.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.register_action_button(gateway_setup_button)

        pairing_button = ttk.Button(actions_frame, text="打开配对审批终端", command=self.open_pairing_terminal_clicked)
        pairing_button.grid(row=0, column=1, sticky="ew")
        self.register_action_button(pairing_button)

        ttk.Label(
            actions_frame,
            text=(
                "说明：如果你在渠道里启用了 DM pairing 策略，后续可以在这个终端里运行 "
                "`hermes pairing approve` 等命令处理配对请求。"
            ),
            style="Muted.TLabel",
            wraplength=920,
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))

    def add_status_row(self, parent: ttk.LabelFrame, row: int, label: str) -> None:
        key = label.lower()
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
        ttk.Label(parent, textvariable=self.status_vars[key], style="Status.TLabel", wraplength=320, justify="left").grid(
            row=row,
            column=1,
            sticky="w",
            padx=(12, 0),
            pady=4,
        )

    def register_action_button(self, button: ttk.Button) -> None:
        self.action_buttons.append(button)

    def apply_theme(self, theme_key: str) -> None:
        palette = THEME_PALETTES[theme_key]
        self.root.configure(bg=palette["bg"])
        self.style.configure("App.TFrame", background=palette["bg"])
        self.style.configure("Card.TFrame", background=palette["surface"])
        self.style.configure("Hero.TFrame", background=palette["surface_alt"])
        self.style.configure("HeroTitle.TLabel", background=palette["surface_alt"], foreground=palette["text"], font=("Segoe UI Semibold", 20))
        self.style.configure("HeroSub.TLabel", background=palette["surface_alt"], foreground=palette["muted"], font=("Segoe UI", 10))
        self.style.configure("Toolbar.TLabelframe", background=palette["surface_alt"], foreground=palette["text"], bordercolor=palette["border"])
        self.style.configure("Toolbar.TLabelframe.Label", background=palette["surface_alt"], foreground=palette["text"])
        self.style.configure("Toolbar.TLabel", background=palette["surface_alt"], foreground=palette["muted"])
        self.style.configure("Section.TLabelframe", background=palette["surface"], foreground=palette["text"], bordercolor=palette["border"])
        self.style.configure("Section.TLabelframe.Label", background=palette["surface"], foreground=palette["text"])
        self.style.configure("TLabel", background=palette["surface"], foreground=palette["text"], font=("Segoe UI", 10))
        self.style.configure("Muted.TLabel", background=palette["surface"], foreground=palette["muted"], font=("Segoe UI", 9))
        self.style.configure("Status.TLabel", background=palette["surface"], foreground=palette["accent"], font=("Segoe UI", 10))
        self.style.configure("TEntry", fieldbackground=palette["input_bg"], foreground=palette["text"], insertcolor=palette["text"])
        self.style.configure("Theme.TCombobox", fieldbackground=palette["input_bg"], foreground=palette["text"])
        self.style.configure("TCombobox", fieldbackground=palette["input_bg"], foreground=palette["text"])
        self.style.configure("TRadiobutton", background=palette["surface"], foreground=palette["text"])
        self.style.map("TRadiobutton", background=[("active", palette["surface"])])
        self.style.configure("TButton", background=palette["button_bg"], foreground=palette["text"], bordercolor=palette["border"], focusthickness=0, padding=8)
        self.style.map(
            "TButton",
            background=[("active", palette["button_active"]), ("pressed", palette["accent_active"])],
            foreground=[("pressed", "#FFFFFF")],
        )
        self.style.configure("Primary.TButton", background=palette["accent"], foreground="#FFFFFF", bordercolor=palette["accent"])
        self.style.map("Primary.TButton", background=[("active", palette["accent_active"]), ("pressed", palette["accent_active"])])
        self.style.configure("Nav.TButton", background=palette["button_bg"], foreground=palette["text"], bordercolor=palette["border"], padding=10)
        self.style.map(
            "Nav.TButton",
            background=[("active", palette["button_active"]), ("pressed", palette["accent_active"])],
            foreground=[("pressed", "#FFFFFF")],
        )
        self.log_text.configure(
            bg=palette["log_bg"],
            fg=palette["log_fg"],
            insertbackground=palette["log_fg"],
            selectbackground=palette["accent"],
        )
        self.refresh_nav_buttons()

    def refresh_nav_buttons(self) -> None:
        for key, button in self.page_buttons.items():
            button.configure(style="Primary.TButton" if key == self.current_page_key else "Nav.TButton")

    def on_theme_selected(self, _event=None) -> None:
        self.apply_theme(THEME_BY_LABEL.get(self.theme_mode_var.get(), "light"))

    def show_page(self, key: str) -> None:
        self.current_page_key = key
        self.page_frames[key].tkraise()
        self.refresh_nav_buttons()

    def on_provider_changed(self) -> None:
        if self.provider_type_var.get() == "openrouter" and not self.base_url_var.get().strip():
            self.base_url_var.set(DEFAULT_OPENROUTER_BASE_URL)

    def log(self, message: str) -> None:
        timestamp = time.strftime("[%H:%M:%S]")
        self.log_queue.put(f"{timestamp} {message}")

    def flush_logs(self) -> None:
        changed = False
        while not self.log_queue.empty():
            changed = True
            line = self.log_queue.get_nowait()
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, line + "\n")
            self.log_text.configure(state=tk.DISABLED)
        if changed:
            self.log_text.see(tk.END)
        self.root.after(120, self.flush_logs)

    def run_background_action(self, action, error_title: str, success_callback=None) -> None:
        if self.is_running:
            self.log("当前有任务正在执行，请稍后再试。")
            return

        def worker() -> None:
            self.is_running = True
            self.root.after(0, lambda: self.set_busy(True))
            try:
                result = action()
                if success_callback is not None:
                    self.root.after(0, lambda value=result: success_callback(value))
            except Exception as exc:
                self.log(f"{error_title}失败：{exc}")
                self.root.after(0, lambda: messagebox.showerror(APP_NAME, f"{error_title}失败：\n{exc}"))
            finally:
                self.is_running = False
                self.root.after(0, self.refresh_statuses)
                self.root.after(0, lambda: self.set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def load_template_defaults(self) -> None:
        template_path = self.base_dir / TEMPLATE_FILENAME
        if not template_path.exists():
            return
        try:
            data = json.loads(template_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self.apply_preset_data(data)

    def load_saved_config(self) -> None:
        if not self.config_path.exists():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self.apply_preset_data(data)

    def apply_preset_data(self, data: dict) -> None:
        self.distro_name_var.set(str(data.get("distro_name", self.distro_name_var.get())).strip() or DEFAULT_DISTRO_HINT)
        self.provider_type_var.set(str(data.get("provider_type", self.provider_type_var.get())).strip() or "openrouter")
        self.model_id_var.set(str(data.get("model_id", self.model_id_var.get())))
        self.base_url_var.set(str(data.get("base_url", self.base_url_var.get())))
        self.api_key_var.set(str(data.get("api_key", self.api_key_var.get())))
        self.on_provider_changed()

    def collect_preset(self) -> HermesPreset:
        provider_type = self.provider_type_var.get().strip() or "openrouter"
        base_url = self.base_url_var.get().strip()
        if provider_type == "openrouter" and not base_url:
            base_url = DEFAULT_OPENROUTER_BASE_URL
        return HermesPreset(
            distro_name=self.distro_name_var.get().strip() or DEFAULT_DISTRO_HINT,
            provider_type=provider_type,
            model_id=self.model_id_var.get().strip(),
            base_url=base_url,
            api_key=self.api_key_var.get().strip(),
        )

    def save_preset(self) -> None:
        try:
            self.config_path.write_text(
                json.dumps(asdict(self.collect_preset()), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存失败：{exc}")
            return
        messagebox.showinfo(APP_NAME, f"已保存到：\n{self.config_path}\n\n注意：文件中会包含 API Key 明文。")

    def set_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        self.start_button.configure(state=state)
        self.detect_button.configure(state=state)
        self.save_button.configure(state=state)
        for button in self.action_buttons:
            button.configure(state=state)

    def find_local_wsl_msi(self) -> Path | None:
        matches = sorted(self.base_dir.glob(LOCAL_WSL_MSI_GLOB))
        return matches[0] if matches else None

    def find_local_distro_package(self) -> Path | None:
        matches = sorted(self.base_dir.glob(LOCAL_WSL_DISTRO_GLOB))
        if not matches:
            return None
        for path in matches:
            if "ubuntu" in path.name.lower():
                return path
        return matches[0]

    def get_distro_install_location(self, distro_name: str) -> Path:
        local_app_data = Path(os.environ.get("LOCALAPPDATA") or self.base_dir)
        return local_app_data / "HermesAuto" / "WSL" / safe_path_component(distro_name)

    def prepare_import_source(self, package_path: Path) -> Path:
        if package_path.suffix.lower() != ".wsl":
            return package_path
        temp_root = Path(os.environ.get("TEMP") or self.base_dir) / "HermesAuto" / "wsl-import-cache"
        temp_root.mkdir(parents=True, exist_ok=True)
        tar_path = temp_root / f"{package_path.stem}.tar"
        if tar_path.exists():
            try:
                source_stat = package_path.stat()
                target_stat = tar_path.stat()
                if target_stat.st_size == source_stat.st_size and target_stat.st_mtime >= source_stat.st_mtime:
                    return tar_path
                tar_path.unlink()
            except OSError:
                pass
        try:
            os.link(package_path, tar_path)
        except OSError:
            shutil.copyfile(package_path, tar_path)
        return tar_path

    def import_local_distro(
        self,
        wsl_path: str,
        distro_name: str,
        package_path: Path,
        *,
        replace_existing: bool,
    ) -> None:
        if replace_existing:
            run_capture([wsl_path, "--terminate", distro_name], timeout=30)
            run_capture([wsl_path, "--shutdown"], timeout=60)
            code, output = run_capture([wsl_path, "--unregister", distro_name], timeout=120)
            if output:
                for line in output.splitlines():
                    line = line.strip()
                    if line:
                        self.log(line)
            if code not in {0, 124}:
                raise RuntimeError(f"注销卡住的发行版失败：{distro_name}")

        install_location = self.get_distro_install_location(distro_name)
        if install_location.exists():
            shutil.rmtree(install_location, ignore_errors=True)
        install_location.parent.mkdir(parents=True, exist_ok=True)

        import_source = self.prepare_import_source(package_path)
        self.log(f"开始通过 wsl --import 导入发行版：{distro_name}")
        run_stream(
            [wsl_path, "--import", distro_name, str(install_location), str(import_source), "--version", "2"],
            self.log,
            timeout=3600,
        )

        manage_code, manage_output = run_capture(
            [wsl_path, "--manage", distro_name, "--set-default-user", "root"],
            timeout=60,
        )
        if manage_output:
            for line in manage_output.splitlines():
                line = line.strip()
                if line:
                    self.log(line)
        if manage_code != 0:
            self.log("未能显式设置默认用户为 root，继续按默认 root 用户处理。")

    def refresh_package_hint(self) -> None:
        msi_path = self.find_local_wsl_msi()
        distro_path = self.find_local_distro_package()
        parts = []
        parts.append(f"WSL 运行时：{msi_path.name}" if msi_path else "WSL 运行时：未检测到离线 msi")
        parts.append(f"Ubuntu 发行版：{distro_path.name}" if distro_path else "Ubuntu 发行版：未检测到 .wsl 包")
        self.package_hint_var.set("离线安装包：\n" + "\n".join(parts))

    def get_wsl_command(self) -> str:
        wsl_path = resolve_command("wsl.exe", "wsl")
        if not wsl_path:
            raise RuntimeError("未检测到 wsl.exe。当前工具仅支持 Windows 10/11 的 WSL2 路线。")
        return wsl_path

    def wsl_supports_from_file(self, wsl_path: str) -> bool:
        _code, output = run_capture([wsl_path, "--help"], timeout=20)
        if "--from-file" in output:
            return True
        version_code, version_output = run_capture([wsl_path, "--version"], timeout=20)
        if version_code == 0 and parse_version_tuple(version_output) >= (2, 4, 0):
            return True
        return False

    def prepare_wsl_features(self, wsl_path: str) -> None:
        code, output = run_capture([wsl_path, "--install", "--no-distribution"], timeout=900)
        if output:
            for line in output.splitlines():
                line = line.strip()
                if line:
                    self.log(line)
        if code != 0:
            self.log("wsl --install --no-distribution 返回非零，继续检测当前 WSL 状态。")

    def ensure_wsl_runtime(self) -> str:
        local_msi = self.find_local_wsl_msi()
        wsl_path = resolve_command("wsl.exe", "wsl")

        if local_msi and (not wsl_path or not self.wsl_supports_from_file(wsl_path)):
            self.log(f"检测到离线 WSL 安装包：{local_msi.name}")
            self.log("开始安装或升级 WSL 运行时。")
            try:
                run_stream(
                    [resolve_command("msiexec.exe", "msiexec") or "msiexec.exe", "/i", str(local_msi), "/qn", "/norestart"],
                    self.log,
                    timeout=1800,
                )
            except RuntimeError as exc:
                self.log(f"WSL MSI 安装返回异常：{exc}")
                self.log("开始复检当前系统里的 WSL 状态。")
            time.sleep(2.0)
            wsl_path = resolve_command("wsl.exe", "wsl")
            if wsl_path and self.wsl_supports_from_file(wsl_path):
                self.log("复检发现 WSL 已可用，跳过 MSI 错误继续执行。")

        if not wsl_path:
            raise RuntimeError("未检测到 wsl.exe，且本目录中也没有可用的 WSL 离线安装包。")

        code, output = run_capture([wsl_path, "--version"], timeout=20)
        if code == 0:
            version_line = first_nonempty_line(output)
            if version_line:
                self.log(f"当前 WSL 版本：{version_line}")

        if not self.wsl_supports_from_file(wsl_path):
            self.log("当前 WSL 不支持 --install --from-file，但本工具会改走 import 路线继续安装发行版。")

        self.prepare_wsl_features(wsl_path)

        code, output = run_capture([wsl_path, "--set-default-version", "2"], timeout=60)
        if output:
            for line in output.splitlines():
                line = line.strip()
                if line:
                    self.log(line)
        if code != 0:
            self.log("设置 WSL 默认版本为 2 失败，继续尝试后续安装。")

        return wsl_path

    def list_distros(self) -> list[str]:
        try:
            wsl_path = self.get_wsl_command()
        except RuntimeError:
            return []
        code, output = run_capture([wsl_path, "-l", "-q"], timeout=20)
        if code != 0:
            return []
        return [line.strip().lstrip("*").strip() for line in output.splitlines() if line.strip()]

    def pick_new_distro(self, before: list[str], after: list[str], expected: str) -> str:
        matched = match_distro_name(after, expected)
        if matched:
            return matched
        before_keys = {item.lower() for item in before}
        new_items = [item for item in after if item.lower() not in before_keys]
        matched = match_distro_name(new_items, expected)
        if matched:
            return matched
        ubuntu_items = [item for item in new_items if "ubuntu" in item.lower()]
        if len(ubuntu_items) == 1:
            return ubuntu_items[0]
        if len(new_items) == 1:
            return new_items[0]
        return ""

    def wsl_command(self, distro_name: str, script: str, *, user: str = "root") -> list[str]:
        command = [self.get_wsl_command(), "-d", distro_name]
        if user:
            command.extend(["-u", user])
        command.extend(["--", "bash", "-lc", script])
        return command

    def wsl_stdin_command(self, distro_name: str, *, user: str = "root") -> list[str]:
        command = [self.get_wsl_command(), "-d", distro_name]
        if user:
            command.extend(["-u", user])
        command.extend(["--", "bash", "-s"])
        return command

    def wsl_run_capture(
        self,
        distro_name: str,
        script: str,
        *,
        user: str = "root",
        timeout: float | None = None,
    ) -> tuple[int, str]:
        return run_capture(self.wsl_command(distro_name, script, user=user), timeout=timeout)

    def wsl_run_stream(
        self,
        distro_name: str,
        script: str,
        *,
        user: str = "root",
        timeout: float | None = None,
    ) -> str:
        return run_stream(self.wsl_command(distro_name, script, user=user), self.log, timeout=timeout)

    def wsl_run_stream_stdin(
        self,
        distro_name: str,
        script: str,
        *,
        user: str = "root",
        timeout: float | None = None,
    ) -> str:
        command = self.wsl_stdin_command(distro_name, user=user)
        self.log(f"$ {subprocess.list2cmdline(command)} <stdin script>")
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            cwd=str(self.base_dir),
            env=os.environ.copy(),
            creationflags=CREATE_NO_WINDOW,
        )
        assert process.stdin is not None
        process.stdin.write(script.encode("utf-8"))
        process.stdin.close()

        output_parts: list[str] = []
        start_time = time.time()
        assert process.stdout is not None
        for raw_line in iter(process.stdout.readline, b""):
            line = decode_wsl_distro_output(raw_line).rstrip("\r\n")
            if line:
                output_parts.append(line)
                self.log(line)
            if timeout is not None and (time.time() - start_time) > timeout:
                process.kill()
                raise RuntimeError("命令执行超时。")

        process.wait()
        output = "\n".join(output_parts)
        if process.returncode != 0:
            raise RuntimeError(f"命令失败，退出码 {process.returncode}")
        return output

    def is_distro_ready(self, distro_name: str) -> bool:
        code, output = self.wsl_run_capture(distro_name, "printf ready", timeout=20)
        return code == 0 and "ready" in output

    def hermes_command_script(self, subcommand: str = "") -> str:
        command_suffix = f" {subcommand.strip()}" if subcommand.strip() else ""
        return (
            'export PATH="$HOME/.local/bin:$PATH"; '
            'source ~/.bashrc >/dev/null 2>&1 || true; '
            f'if command -v hermes >/dev/null 2>&1; then hermes{command_suffix}; '
            f'elif [ -x "$HOME/.hermes/hermes-agent/venv/bin/hermes" ]; then "$HOME/.hermes/hermes-agent/venv/bin/hermes"{command_suffix}; '
            "else exit 127; fi"
        )

    def wait_for_distro_ready(self, distro_name: str, timeout_seconds: float) -> bool:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            if self.is_distro_ready(distro_name):
                return True
            time.sleep(2.0)
        return False

    def get_hermes_home(self, distro_name: str) -> str:
        code, output = self.wsl_run_capture(distro_name, 'printf "%s" "$HOME"', timeout=20)
        if code != 0 or not output.strip():
            raise RuntimeError("无法读取 WSL 内 HOME 路径。")
        return output.strip()

    def hermes_python_script(self, python_code: str) -> str:
        safe_code = python_code.replace("'", "'\"'\"'")
        return (
            'export PATH="$HOME/.local/bin:$PATH"; '
            'source ~/.bashrc >/dev/null 2>&1 || true; '
            'if [ -x "$HOME/.hermes/hermes-agent/venv/bin/python" ]; then '
            f'"$HOME/.hermes/hermes-agent/venv/bin/python" -c \'{safe_code}\'; '
            'elif command -v python3 >/dev/null 2>&1; then '
            f'python3 -c \'{safe_code}\'; '
            "else exit 127; fi"
        )

    def channel_status_script(self, channel_key: str) -> str:
        if channel_key == "feishu":
            return (
                'ENV_FILE="$HOME/.hermes/.env"; '
                'if [ -f "$ENV_FILE" ] && grep -Eq "^FEISHU_APP_ID=.+" "$ENV_FILE" && grep -Eq "^FEISHU_APP_SECRET=.+" "$ENV_FILE"; '
                'then printf configured; else printf missing; fi'
            )
        if channel_key == "weixin":
            return (
                'ENV_FILE="$HOME/.hermes/.env"; '
                'if [ -f "$ENV_FILE" ] && grep -Eq "^WEIXIN_ACCOUNT_ID=.+" "$ENV_FILE" && grep -Eq "^WEIXIN_TOKEN=.+" "$ENV_FILE"; '
                'then printf configured; else printf missing; fi'
            )
        raise ValueError(f"不支持的渠道：{channel_key}")

    def probe_channel_status(self, distro_name: str, channel_key: str) -> str:
        code, output = self.wsl_run_capture(distro_name, self.channel_status_script(channel_key), timeout=20)
        configured = code == 0 and "configured" in output
        if channel_key == "feishu":
            return "已配置 | 已写入 App ID / App Secret" if configured else "未配置 | 还没接入飞书 / Lark"
        if channel_key == "weixin":
            return "已配置 | 已保存 account_id / token" if configured else "未配置 | 还没接入微信 / Weixin"
        return "未配置"

    def refresh_statuses(self) -> None:
        self.refresh_package_hint()
        try:
            wsl_path = self.get_wsl_command()
            status_code, status_output = run_capture([wsl_path, "--status"], timeout=20)
            if status_code == 0:
                self.status_vars["wsl"].set(first_nonempty_line(status_output) or f"已检测到 | {wsl_path}")
            elif status_code == 124:
                self.status_vars["wsl"].set(f"已检测到命令，但 WSL 响应较慢/首次初始化中 | {wsl_path}")
            else:
                self.status_vars["wsl"].set(f"已检测到命令，但 WSL 尚未完全初始化 | {wsl_path}")
        except RuntimeError as exc:
            self.status_vars["wsl"].set(str(exc))
            self.status_vars["distro"].set("未检测到")
            self.status_vars["git"].set("未检测到")
            self.status_vars["hermes"].set("未检测到")
            self.status_vars["config"].set("未检测到")
            self.status_vars["feishu"].set("未检测到")
            self.status_vars["weixin"].set("未检测到")
            return

        distro_hint = self.collect_preset().distro_name
        distros = self.list_distros()
        matched_distro = match_distro_name(distros, distro_hint)
        if not matched_distro:
            self.status_vars["distro"].set(f"未安装匹配的发行版 | 目标={distro_hint}")
            self.status_vars["git"].set("未检测到")
            self.status_vars["hermes"].set("未检测到")
            self.status_vars["config"].set("未检测到")
            self.status_vars["feishu"].set("未检测到")
            self.status_vars["weixin"].set("未检测到")
            return

        ready_code, ready_output = self.wsl_run_capture(matched_distro, "printf ready", timeout=20)
        if ready_code == 0 and "ready" in ready_output:
            self.status_vars["distro"].set(f"已就绪 | {matched_distro}")
        elif ready_code == 124:
            self.status_vars["distro"].set(f"已安装但响应较慢/首次初始化中 | {matched_distro}")
            self.status_vars["git"].set("等待 WSL 响应")
            self.status_vars["hermes"].set("等待 WSL 响应")
            self.status_vars["config"].set("等待 WSL 响应")
            self.status_vars["feishu"].set("等待 WSL 响应")
            self.status_vars["weixin"].set("等待 WSL 响应")
            return
        else:
            self.status_vars["distro"].set(f"已安装但未完成初始化 | {matched_distro}")
            self.status_vars["git"].set("等待首次初始化")
            self.status_vars["hermes"].set("等待首次初始化")
            self.status_vars["config"].set("等待首次初始化")
            self.status_vars["feishu"].set("等待首次初始化")
            self.status_vars["weixin"].set("等待首次初始化")
            return

        git_code, git_output = self.wsl_run_capture(matched_distro, "git --version", timeout=20)
        self.status_vars["git"].set(f"已安装 | {git_output.strip()}" if git_code == 0 else "未安装")

        hermes_code, hermes_output = self.wsl_run_capture(
            matched_distro,
            self.hermes_command_script("version"),
            timeout=20,
        )
        self.status_vars["hermes"].set(
            f"已安装 | {parse_version_from_text(hermes_output)}" if hermes_code == 0 else "未安装"
        )

        config_code, config_output = self.wsl_run_capture(
            matched_distro,
            'if [ -f "$HOME/.hermes/config.yaml" ]; then printf "config"; else printf "missing"; fi',
            timeout=20,
        )
        self.status_vars["config"].set(
            "已写入 ~/.hermes/config.yaml" if config_code == 0 and "config" in config_output else "未写入"
        )
        self.status_vars["feishu"].set(self.probe_channel_status(matched_distro, "feishu"))
        self.status_vars["weixin"].set(self.probe_channel_status(matched_distro, "weixin"))

    def validate_before_start(self, preset: HermesPreset) -> str:
        if not preset.distro_name:
            return "请填写目标发行版名称，建议保留 Ubuntu。"
        if not preset.model_id:
            return "请填写模型 ID。"
        if preset.provider_type == "openrouter":
            if not preset.api_key:
                return "OpenRouter 模式需要填写 API Key。"
            if not preset.base_url:
                self.base_url_var.set(DEFAULT_OPENROUTER_BASE_URL)
        elif preset.provider_type == "custom":
            if not preset.base_url:
                return "自定义 OpenAI 兼容接口需要填写 Base URL。"
        else:
            return "Provider 只支持 openrouter 或 custom。"
        return ""

    def start_install(self) -> None:
        preset = self.collect_preset()
        validation_error = self.validate_before_start(preset)
        if validation_error:
            messagebox.showerror(APP_NAME, validation_error)
            return
        if self.is_running:
            return
        self.is_running = True
        self.set_busy(True)
        threading.Thread(target=self.install_worker, args=(preset,), daemon=True).start()

    def install_worker(self, preset: HermesPreset) -> None:
        try:
            self.log("开始执行 Hermes Agent 一键安装。")
            self.log(f"目标发行版：{preset.distro_name}")
            self.log(f"Provider：{preset.provider_type}")
            self.log(f"模型 ID：{preset.model_id}")
            self.log(f"Base URL：{preset.base_url or '(空)'}")
            self.log(f"API Key：{redact_api_key(preset.api_key)}")
            self.ensure_wsl_runtime()
            distro_name = self.ensure_distro_installed(preset)
            self.ensure_wsl_packages(distro_name)
            self.ensure_hermes_installed(distro_name)
            self.write_hermes_config(distro_name, preset)
            self.verify_hermes_install(distro_name)
            self.log("Hermes Agent 安装流程完成。")
            self.root.after(0, self.refresh_statuses)
            self.root.after(
                0,
                lambda: messagebox.showinfo(
                    APP_NAME,
                    "Hermes Agent 已安装完成，可以到“日常使用”页直接打开终端或启动 Gateway。",
                ),
            )
        except Exception as exc:
            self.log(f"安装失败：{exc}")
            self.root.after(0, lambda: messagebox.showerror(APP_NAME, f"安装失败：\n{exc}"))
        finally:
            self.is_running = False
            self.root.after(0, lambda: self.set_busy(False))

    def ensure_distro_installed(self, preset: HermesPreset) -> str:
        wsl_path = self.get_wsl_command()
        local_distro = self.find_local_distro_package()
        desired_name = infer_offline_distro_name(local_distro, preset.distro_name) if local_distro else preset.distro_name
        before_distros = self.list_distros()
        matched = match_distro_name(before_distros, desired_name)
        if matched and self.wait_for_distro_ready(matched, 30):
            self.log(f"目标发行版已可用：{matched}")
            return matched
        if matched:
            if local_distro:
                self.log(f"检测到 {matched} 已注册但卡在首次初始化，准备改用 import 方式重建。")
                self.log("这样会绕开 Ubuntu 首次创建用户的 OOBE，直接以 root 默认用户导入。")
                self.import_local_distro(wsl_path, matched, local_distro, replace_existing=True)
                if not self.wait_for_distro_ready(matched, 120):
                    raise RuntimeError(f"{matched} 已重新导入，但系统仍未完成启动。请重启系统后再继续。")
                self.log(f"发行版修复完成：{matched}")
                return matched
            raise RuntimeError(f"{matched} 已安装但还没完成首次初始化，请先手动打开一次该发行版或重启系统。")

        if local_distro:
            self.log(f"检测到离线 Ubuntu 包：{local_distro.name}")
            self.log("离线安装改走 wsl --import，直接导入为 root 默认用户，绕开 Ubuntu 首次 OOBE。")
            self.import_local_distro(wsl_path, desired_name, local_distro, replace_existing=False)
            matched = desired_name
        else:
            self.log(f"未发现离线 .wsl 包，改为在线执行 wsl --install -d {preset.distro_name}。")
            run_stream([wsl_path, "--install", "-d", preset.distro_name], self.log, timeout=3600)
            after_distros = self.list_distros()
            matched = self.pick_new_distro(before_distros, after_distros, preset.distro_name)
            if not matched:
                raise RuntimeError("发行版安装命令已执行，但还没有检测到新的 Ubuntu 发行版。通常需要重启后再继续。")

        if not self.wait_for_distro_ready(matched, 120):
            raise RuntimeError(f"{matched} 已注册，但首次初始化还没完成。请手动打开一次该发行版或重启后再继续。")

        self.log(f"发行版安装完成：{matched}")
        return matched

    def ensure_wsl_packages(self, distro_name: str) -> None:
        self.log("检查 WSL 内 Git / curl / ca-certificates。")
        code, _ = self.wsl_run_capture(distro_name, "git --version", timeout=20)
        if code == 0:
            self.log("WSL 内已检测到 Git。")
            return
        install_script = (
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update && apt-get install -y git curl ca-certificates"
        )
        self.wsl_run_stream(distro_name, install_script, timeout=1800)
        code, output = self.wsl_run_capture(distro_name, "git --version", timeout=20)
        if code != 0:
            raise RuntimeError("WSL 内 Git 安装后仍不可用。")
        self.log(f"WSL 内 Git 安装完成：{output.strip()}")

    def ensure_uv_available(self, distro_name: str) -> None:
        version_script = (
            'export PATH="$HOME/.local/bin:$PATH"; '
            'if command -v uv >/dev/null 2>&1; then uv --version; '
            'elif [ -x "$HOME/.local/bin/uv" ]; then "$HOME/.local/bin/uv" --version; '
            "else exit 1; fi"
        )
        code, output = self.wsl_run_capture(distro_name, version_script, timeout=20)
        if code == 0:
            self.log(f"WSL 内已检测到 uv：{first_nonempty_line(output) or output.strip()}")
            return

        self.log("未检测到 uv，准备通过 apt + pip 预装，绕开 astral.sh 下载失败的问题。")
        install_script = (
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update && "
            "apt-get install -y python3-pip python3-venv && "
            "python3 -m pip install --break-system-packages uv"
        )
        self.wsl_run_stream(distro_name, install_script, timeout=3600)

        code, output = self.wsl_run_capture(distro_name, version_script, timeout=30)
        if code != 0:
            raise RuntimeError("uv 预装后仍不可用。")
        self.log(f"uv 预装完成：{first_nonempty_line(output) or output.strip()}")

    def install_hermes_from_tarball(self, distro_name: str) -> None:
        self.log("开始执行兼容安装流程：GitHub tarball + uv。")
        script = f"""
set -e
export PATH="$HOME/.local/bin:$PATH"
HERMES_HOME="$HOME/.hermes"
INSTALL_DIR="$HERMES_HOME/hermes-agent"
ARCHIVE_PATH="/tmp/hermes-agent-main.tar.gz"

mkdir -p "$HERMES_HOME"
rm -rf "$INSTALL_DIR"
mkdir -p "$INSTALL_DIR"

curl -L --fail --silent --show-error {HERMES_TARBALL_URL} -o "$ARCHIVE_PATH"
tar -xzf "$ARCHIVE_PATH" --strip-components=1 -C "$INSTALL_DIR"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y build-essential python3-dev libffi-dev

uv python install 3.11
uv venv "$INSTALL_DIR/venv" --python 3.11
export VIRTUAL_ENV="$INSTALL_DIR/venv"

cd "$INSTALL_DIR"
if ! uv pip install -e ".[all]"; then
    uv pip install -e "."
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$INSTALL_DIR/venv/bin/hermes" "$HOME/.local/bin/hermes"

touch "$HOME/.bashrc" "$HOME/.profile"
grep -q 'PATH="$HOME/.local/bin:$PATH"' "$HOME/.bashrc" || printf '\\n# Hermes Agent\\nexport PATH="$HOME/.local/bin:$PATH"\\n' >> "$HOME/.bashrc"
grep -q 'PATH="$HOME/.local/bin:$PATH"' "$HOME/.profile" || printf '\\n# Hermes Agent\\nexport PATH="$HOME/.local/bin:$PATH"\\n' >> "$HOME/.profile"

if [ ! -f "$HERMES_HOME/.env" ] && [ -f "$INSTALL_DIR/.env.example" ]; then
    cp "$INSTALL_DIR/.env.example" "$HERMES_HOME/.env"
fi
if [ ! -f "$HERMES_HOME/config.yaml" ] && [ -f "$INSTALL_DIR/cli-config.yaml.example" ]; then
    cp "$INSTALL_DIR/cli-config.yaml.example" "$HERMES_HOME/config.yaml"
fi

if [ -f "$INSTALL_DIR/package.json" ] && command -v npm >/dev/null 2>&1; then
    npm install --silent || true
fi
"""
        self.wsl_run_stream_stdin(distro_name, script, timeout=3600)
        self.log("兼容安装流程执行完成。")

    def ensure_hermes_installed(self, distro_name: str) -> None:
        version_script = self.hermes_command_script("version")
        code, output = self.wsl_run_capture(distro_name, version_script, timeout=20)
        if code == 0:
            self.log(f"Hermes 已存在：{parse_version_from_text(output)}")
            return

        self.ensure_uv_available(distro_name)
        self.log("开始执行 Hermes 官方 install.sh。")
        self.log("按官方文档，Git 之外的 Python / Node / uv / ripgrep / ffmpeg 等依赖将由安装器在 WSL 内自动处理。")
        install_script = f"curl -fsSL {HERMES_INSTALL_URL} | bash -s -- --skip-setup"
        try:
            self.wsl_run_stream(distro_name, install_script, timeout=3600)
        except RuntimeError as exc:
            self.log(f"Hermes 官方安装脚本失败：{exc}")
            self.log("准备改用 GitHub tarball 兼容安装流程，绕开 Git clone / astral.sh 等网络问题。")
            self.install_hermes_from_tarball(distro_name)

        code, output = self.wsl_run_capture(distro_name, version_script, timeout=30)
        if code != 0:
            raise RuntimeError("Hermes 安装完成后仍未检测到命令。")
        self.log(f"Hermes 安装完成：{parse_version_from_text(output)}")

    def write_hermes_config(self, distro_name: str, preset: HermesPreset) -> None:
        home_dir = self.get_hermes_home(distro_name)
        config_dir = f"{home_dir}/{HERMES_CONFIG_DIR}"
        base_url = preset.base_url.strip() or DEFAULT_OPENROUTER_BASE_URL
        provider_name = "openrouter" if preset.provider_type == "openrouter" else "custom"

        config_text = "\n".join(
            [
                "# Generated by Hermes Agent 中文助手",
                "model:",
                f"  default: {quote_yaml(preset.model_id)}",
                f"  provider: {quote_yaml(provider_name)}",
                f"  base_url: {quote_yaml(base_url)}",
                "",
            ]
        )
        env_lines = ["# Generated by Hermes Agent 中文助手"]
        if provider_name == "openrouter":
            env_lines.append(f"OPENROUTER_API_KEY={preset.api_key}")
            env_lines.append(f"OPENROUTER_BASE_URL={base_url}")
        else:
            if preset.api_key:
                env_lines.append(f"OPENAI_API_KEY={preset.api_key}")
            env_lines.append(f"OPENAI_BASE_URL={base_url}")
        env_text = "\n".join(env_lines) + "\n"

        script = (
            f'mkdir -p "{config_dir}"\n'
            f'cat > "{config_dir}/{HERMES_CONFIG_FILENAME}" <<\'EOF_CONFIG\'\n{config_text}\nEOF_CONFIG\n'
            f'cat > "{config_dir}/{HERMES_ENV_FILENAME}" <<\'EOF_ENV\'\n{env_text}EOF_ENV\n'
        )
        self.log("开始写入 ~/.hermes/config.yaml 和 .env。")
        self.wsl_run_stream_stdin(distro_name, script, timeout=60)
        self.log("Hermes 配置写入完成。")

    def verify_hermes_install(self, distro_name: str) -> None:
        self.log("执行 hermes version 验证安装结果。")
        self.wsl_run_stream(distro_name, self.hermes_command_script("version"), timeout=60)
        code, output = self.wsl_run_capture(distro_name, self.hermes_command_script("status"), timeout=120)
        if output:
            for line in output.splitlines():
                line = line.strip()
                if line:
                    self.log(line)
        if code != 0:
            self.log("hermes status 返回非零，通常代表模型配置或网络仍需调整，但 Hermes 主程序已安装。")

    def get_ready_distro(self) -> str:
        preset = self.collect_preset()
        distros = self.list_distros()
        matched = match_distro_name(distros, preset.distro_name)
        if not matched:
            raise RuntimeError(f"未检测到匹配的发行版：{preset.distro_name}")
        if not self.is_distro_ready(matched):
            raise RuntimeError(f"{matched} 尚未完成首次初始化。")
        return matched

    def launch_wsl_console(self, script: str) -> None:
        distro_name = self.get_ready_distro()
        command = self.wsl_command(distro_name, script, user="root")
        self.log(f"$ {subprocess.list2cmdline(command)}")
        subprocess.Popen(
            command,
            cwd=str(self.base_dir),
            env=os.environ.copy(),
            shell=False,
            creationflags=CREATE_NEW_CONSOLE,
        )

    def open_hermes_terminal_for_ui(self) -> str:
        self.launch_wsl_console(f"{self.hermes_command_script()}; exec bash")
        self.log("Hermes 终端已打开。")
        return "terminal"

    def run_gateway_setup_wizard_for_ui(self) -> str:
        self.launch_wsl_console(f"{self.hermes_command_script('setup gateway')}; exec bash")
        self.log("消息渠道总向导已打开。")
        return "gateway_setup"

    def run_feishu_setup_for_ui(self) -> str:
        script = (
            f"{self.hermes_python_script('from hermes_cli.gateway import _setup_feishu; _setup_feishu()')}; "
            'printf "\\n飞书配置流程已结束。若 Gateway 已在运行，请手动重启一次。\\n"; '
            "exec bash"
        )
        self.launch_wsl_console(script)
        self.log("飞书 / Lark 配置终端已打开。")
        return "feishu"

    def run_weixin_setup_for_ui(self) -> str:
        script = (
            f"{self.hermes_python_script('from hermes_cli.gateway import _setup_weixin; _setup_weixin()')}; "
            'printf "\\n微信配置流程已结束。若 Gateway 已在运行，请手动重启一次。\\n"; '
            "exec bash"
        )
        self.launch_wsl_console(script)
        self.log("微信 / Weixin 配置终端已打开。")
        return "weixin"

    def open_pairing_terminal_for_ui(self) -> str:
        self.launch_wsl_console(f"{self.hermes_command_script('pairing --help')}; exec bash")
        self.log("配对审批终端已打开。")
        return "pairing"

    def run_gateway_for_ui(self) -> str:
        self.launch_wsl_console(f"{self.hermes_command_script('gateway run')}; exec bash")
        self.log("Gateway 窗口已打开。")
        return "gateway"

    def run_doctor_for_ui(self) -> str:
        distro_name = self.get_ready_distro()
        self.wsl_run_stream(distro_name, self.hermes_command_script("doctor"), timeout=300)
        return "doctor"

    def run_status_for_ui(self) -> str:
        distro_name = self.get_ready_distro()
        self.wsl_run_stream(distro_name, self.hermes_command_script("status"), timeout=120)
        return "status"

    def open_config_dir_for_ui(self) -> str:
        distro_name = self.get_ready_distro()
        unc_path = fr"\\wsl$\{distro_name}\root\.hermes"
        if not os.path.exists(unc_path):
            raise RuntimeError(f"未找到配置目录：{unc_path}")
        os.startfile(unc_path)
        self.log(f"已打开配置目录：{unc_path}")
        return unc_path

    def open_hermes_terminal_clicked(self) -> None:
        self.run_background_action(self.open_hermes_terminal_for_ui, "打开 Hermes 终端")

    def run_gateway_clicked(self) -> None:
        self.run_background_action(self.run_gateway_for_ui, "启动 Gateway")

    def run_gateway_setup_clicked(self) -> None:
        self.run_background_action(self.run_gateway_setup_wizard_for_ui, "打开消息渠道总向导")

    def run_feishu_setup_clicked(self) -> None:
        self.run_background_action(self.run_feishu_setup_for_ui, "配置飞书 / Lark")

    def run_weixin_setup_clicked(self) -> None:
        self.run_background_action(self.run_weixin_setup_for_ui, "配置微信 / Weixin")

    def open_pairing_terminal_clicked(self) -> None:
        self.run_background_action(self.open_pairing_terminal_for_ui, "打开配对审批终端")

    def run_doctor_clicked(self) -> None:
        self.run_background_action(self.run_doctor_for_ui, "运行 hermes doctor")

    def run_status_clicked(self) -> None:
        self.run_background_action(self.run_status_for_ui, "查看 Hermes 状态")

    def open_config_dir_clicked(self) -> None:
        self.run_background_action(self.open_config_dir_for_ui, "打开配置目录")


def main() -> None:
    root = tk.Tk()
    InstallerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
