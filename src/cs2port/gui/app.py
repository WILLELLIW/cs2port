"""Thin native tkinter desktop GUI shell that strictly delegates to the `cs2port` CLI."""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cs2port import __version__
from cs2port.env.probe import probe_environment

_VALID_PRESETS = ("preview", "fast", "full")
_VALID_PBR_MODES = ("heuristic", "onnx", "deepbump", "auto")


@dataclass
class GuiTaskConfig:
    """Declarative form state translated directly into CLI arguments."""

    map_path: str = ""
    addon_name: str = ""
    output_dir: str = "work/gui_out"
    compile_preset: str = "fast"
    pbr_mode: str = "heuristic"
    compile_map: bool = False
    tour_mode: bool = True
    boost_indoor_lights: bool = True
    model_fallback: bool = True
    allow_restart_cs2: bool = False


def derive_default_addon_name(map_path: str) -> str:
    """Build a CS2-safe addon identifier from a `.bsp`/`.vmf` path."""
    raw = map_path.strip()
    if not raw:
        return ""
    stem = Path(raw).stem.lower()
    slug = re.sub(r"[^a-z0-9_]+", "_", stem).strip("_")
    if not slug:
        slug = "map"
    if not slug.startswith("cs2port_"):
        slug = f"cs2port_{slug}"
    return slug[:48]


def resolve_cli_prefix(
    *,
    frozen: bool | None = None,
    executable: str | None = None,
) -> list[str]:
    """Resolve subprocess command prefix for both editable venv and frozen PyInstaller exe."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    exe = executable or sys.executable
    if is_frozen:
        return [exe]
    return [exe, "-m", "cs2port"]


def build_cli_command(
    action: str,
    cfg: GuiTaskConfig,
    *,
    cli_prefix: list[str] | None = None,
) -> list[str]:
    """Translate a GUI action and form state into an exact `cs2port` CLI invocation."""
    prefix = list(cli_prefix) if cli_prefix is not None else resolve_cli_prefix()
    act = action.strip().lower()

    if act == "doctor":
        return [*prefix, "doctor"]

    if act == "inspect":
        mp = cfg.map_path.strip()
        if not mp:
            raise ValueError("请先选择待体检的 .bsp 或 .vmf 地图文件。")
        out_dir = Path(cfg.output_dir.strip() or "work/gui_out") / f"{Path(mp).stem}_inspect"
        return [*prefix, "inspect", mp, "--out", str(out_dir)]

    if act == "port":
        mp = cfg.map_path.strip()
        if not mp:
            raise ValueError("请先选择待移植的 .bsp 或 .vmf 地图文件。")
        addon = cfg.addon_name.strip() or derive_default_addon_name(mp)
        preset = cfg.compile_preset if cfg.compile_preset in _VALID_PRESETS else "fast"
        pbr = cfg.pbr_mode if cfg.pbr_mode in _VALID_PBR_MODES else "heuristic"
        cmd = [
            *prefix,
            "port",
            mp,
            "--addon",
            addon,
            "--compile-preset",
            preset,
            "--pbr-mode",
            pbr,
            "--compile-map" if cfg.compile_map else "--no-compile-map",
            "--tour-mode" if cfg.tour_mode else "--no-tour-mode",
            "--boost-indoor-lights" if cfg.boost_indoor_lights else "--no-boost-indoor-lights",
            "--model-fallback" if cfg.model_fallback else "--no-model-fallback",
        ]
        return cmd

    if act == "benchmark":
        out_dir = Path(cfg.output_dir.strip() or "work/gui_out") / "benchmark"
        cmd = [*prefix, "benchmark"]
        mp = cfg.map_path.strip()
        if mp:
            cmd.append(mp)
        cmd.extend(["--out", str(out_dir)])
        return cmd

    if act == "launch":
        addon = cfg.addon_name.strip() or derive_default_addon_name(cfg.map_path)
        if not addon:
            raise ValueError("请填写目标 CS2 Addon 名称或先选择地图。")
        cmd = [*prefix, "launch", addon]
        if cfg.allow_restart_cs2:
            cmd.append("--restart")
        return cmd

    raise ValueError(f"不支持的操作类型：{action}")


def detect_report_html_path(log_text: str, output_dir: str = "") -> Path | None:
    """Locate the most recent HTML report path mentioned in CLI logs or output_dir."""
    patterns = (
        r"HTML\s*报告[：:]\s*(.+\.html)",
        r"([A-Za-z]:\\[^\r\n\"']+\.html)",
        r"(/[^\r\n\"']+\.html)",
    )
    for pat in patterns:
        matches = re.findall(pat, log_text)
        for raw in reversed(matches):
            cand = Path(raw.strip().strip("\"'"))
            if cand.exists():
                return cand

    if output_dir:
        root = Path(output_dir)
        if root.exists():
            htmls = sorted(root.rglob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True)
            if htmls:
                return htmls[0]
    return None


class Cs2PortGuiApp:
    """Minimal tkinter/ttk shell around the `cs2port` CLI."""

    def __init__(
        self,
        root: Any,
        *,
        initial_map: Path | None = None,
        initial_addon: str | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import scrolledtext, ttk

        self.tk = tk
        self.ttk = ttk
        self.root = root
        self.root.title(f"cs2port v{__version__} — Source 1 -> CS2 地图移植工作台")
        self.root.geometry("920x680")
        self.root.minsize(780, 560)

        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        self._proc: subprocess.Popen[str] | None = None
        self._log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._last_report_html: Path | None = None
        self._full_log_chunks: list[str] = []

        # Form state variables
        init_map_str = str(initial_map.resolve()) if initial_map else ""
        init_addon_str = initial_addon or derive_default_addon_name(init_map_str)
        self.var_map = tk.StringVar(value=init_map_str)
        self.var_addon = tk.StringVar(value=init_addon_str)
        self.var_out = tk.StringVar(value="work/gui_out")
        self.var_preset = tk.StringVar(value="fast")
        self.var_pbr = tk.StringVar(value="heuristic")
        self.var_compile_map = tk.BooleanVar(value=True)
        self.var_tour = tk.BooleanVar(value=True)
        self.var_boost_lights = tk.BooleanVar(value=True)
        self.var_model_fallback = tk.BooleanVar(value=True)
        self.var_restart_cs2 = tk.BooleanVar(value=False)
        self.var_env_badge = tk.StringVar(value="正在检测本机 CS2 工具链...")
        self.var_status = tk.StringVar(value="就绪（所有操作均调用 cs2port CLI，不复制管线逻辑）")

        self._action_buttons: list[Any] = []
        self._build_layout(scrolledtext)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_queue)
        threading.Thread(target=self._probe_env_async, daemon=True).start()

    def _build_layout(self, scrolledtext: Any) -> None:
        tk = self.tk
        ttk = self.ttk

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)

        # Header
        hdr = ttk.Frame(outer)
        hdr.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(
            hdr,
            text=f"cs2port v{__version__}",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(side=tk.LEFT)
        ttk.Label(
            hdr,
            textvariable=self.var_env_badge,
            foreground="#1d4ed8",
            font=("Microsoft YaHei UI", 9),
        ).pack(side=tk.RIGHT)

        # Section 1: Map & Addon paths
        sec_paths = ttk.LabelFrame(outer, text="1. 输入地图与目标 Addon", padding=10)
        sec_paths.pack(fill=tk.X, pady=(0, 8))
        sec_paths.columnconfigure(1, weight=1)

        ttk.Label(sec_paths, text="地图文件 (.bsp / .vmf):").grid(row=0, column=0, sticky=tk.W, padx=(0, 8))
        ttk.Entry(sec_paths, textvariable=self.var_map).grid(row=0, column=1, sticky=tk.EW)
        ttk.Button(sec_paths, text="浏览...", command=self._browse_map).grid(row=0, column=2, padx=(6, 0))

        ttk.Label(sec_paths, text="CS2 Addon 名称:").grid(
            row=1, column=0, sticky=tk.W, padx=(0, 8), pady=(6, 0)
        )
        ttk.Entry(sec_paths, textvariable=self.var_addon).grid(row=1, column=1, sticky=tk.EW, pady=(6, 0))
        ttk.Button(sec_paths, text="自动命名", command=self._auto_addon).grid(
            row=1, column=2, padx=(6, 0), pady=(6, 0)
        )

        ttk.Label(sec_paths, text="体检/基准输出目录:").grid(
            row=2, column=0, sticky=tk.W, padx=(0, 8), pady=(6, 0)
        )
        ttk.Entry(sec_paths, textvariable=self.var_out).grid(row=2, column=1, sticky=tk.EW, pady=(6, 0))
        ttk.Button(sec_paths, text="选择目录...", command=self._browse_out).grid(
            row=2, column=2, padx=(6, 0), pady=(6, 0)
        )

        # Section 2: Porting & Compile options
        sec_opts = ttk.LabelFrame(outer, text="2. 移植与编译参数", padding=10)
        sec_opts.pack(fill=tk.X, pady=(0, 8))

        row_combo = ttk.Frame(sec_opts)
        row_combo.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(row_combo, text="整图编译预设:").pack(side=tk.LEFT)
        ttk.Combobox(
            row_combo,
            textvariable=self.var_preset,
            values=_VALID_PRESETS,
            state="readonly",
            width=12,
        ).pack(side=tk.LEFT, padx=(6, 18))

        ttk.Label(row_combo, text="PBR 合成后端:").pack(side=tk.LEFT)
        ttk.Combobox(
            row_combo,
            textvariable=self.var_pbr,
            values=_VALID_PBR_MODES,
            state="readonly",
            width=12,
        ).pack(side=tk.LEFT, padx=(6, 18))

        ttk.Checkbutton(
            row_combo,
            text="编译整图 (.vpk)",
            variable=self.var_compile_map,
        ).pack(side=tk.LEFT)

        row_flags = ttk.Frame(sec_opts)
        row_flags.pack(fill=tk.X)
        ttk.Checkbutton(
            row_flags, text="跑图模式 (60m/V键飞行)", variable=self.var_tour
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            row_flags, text="室内暗灯补偿", variable=self.var_boost_lights
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            row_flags, text="缺模原生回退", variable=self.var_model_fallback
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            row_flags, text="进图允许重启 CS2", variable=self.var_restart_cs2
        ).pack(side=tk.LEFT)

        # Section 3: Action buttons
        bar = ttk.Frame(outer)
        bar.pack(fill=tk.X, pady=(0, 8))

        actions = [
            ("环境体检 Doctor", "doctor"),
            ("仅体检 Inspect", "inspect"),
            ("一键移植 Port", "port"),
            ("多图基准 Benchmark", "benchmark"),
            ("启动 CS2 进图", "launch"),
        ]
        for label, act_key in actions:
            btn = ttk.Button(bar, text=label, command=lambda a=act_key: self._run_action(a))
            btn.pack(side=tk.LEFT, padx=(0, 6))
            self._action_buttons.append(btn)

        self.btn_open_html = ttk.Button(bar, text="打开 HTML 报告", command=self._open_report)
        self.btn_open_html.pack(side=tk.LEFT, padx=(6, 6))

        self.btn_cancel = ttk.Button(
            bar, text="中止任务", command=self._cancel_task, state=tk.DISABLED
        )
        self.btn_cancel.pack(side=tk.RIGHT)

        # Section 4: Live CLI Log Console
        sec_log = ttk.LabelFrame(outer, text="3. 实时 CLI 执行日志", padding=8)
        sec_log.pack(fill=tk.BOTH, expand=True)

        self.log_box = scrolledtext.ScrolledText(
            sec_log,
            wrap=tk.WORD,
            font=("Consolas", 9),
            background="#ffffff",
            foreground="#111827",
            state=tk.DISABLED,
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)

        # Status bar
        status_bar = ttk.Frame(outer)
        status_bar.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(status_bar, textvariable=self.var_status, foreground="#374151").pack(side=tk.LEFT)
        ttk.Button(status_bar, text="清空日志", command=self._clear_log).pack(side=tk.RIGHT)

    def _probe_env_async(self) -> None:
        try:
            rep = probe_environment()
            tier_text = f"环境分级：{rep.tier}"
            if rep.cs2_root:
                tier_text += " | CS2 工具链就绪"
            if rep.csgo_pak01_vpk:
                tier_text += " | Tier 3 Legacy VPK 已挂载"
            self._log_queue.put(("env", tier_text))
        except Exception as exc:  # noqa: BLE001
            self._log_queue.put(("env", f"环境检测异常：{exc}"))

    def _browse_map(self) -> None:
        from tkinter import filedialog

        picked = filedialog.askopenfilename(
            title="选择 Source 1 地图 (.bsp / .vmf)",
            filetypes=[("Source 1 地图", "*.bsp *.vmf"), ("所有文件", "*.*")],
        )
        if picked:
            self.var_map.set(picked)
            if not self.var_addon.get().strip():
                self.var_addon.set(derive_default_addon_name(picked))

    def _browse_out(self) -> None:
        from tkinter import filedialog

        picked = filedialog.askdirectory(title="选择报告输出目录")
        if picked:
            self.var_out.set(picked)

    def _auto_addon(self) -> None:
        derived = derive_default_addon_name(self.var_map.get())
        if derived:
            self.var_addon.set(derived)

    def _current_config(self) -> GuiTaskConfig:
        return GuiTaskConfig(
            map_path=self.var_map.get(),
            addon_name=self.var_addon.get(),
            output_dir=self.var_out.get(),
            compile_preset=self.var_preset.get(),
            pbr_mode=self.var_pbr.get(),
            compile_map=self.var_compile_map.get(),
            tour_mode=self.var_tour.get(),
            boost_indoor_lights=self.var_boost_lights.get(),
            model_fallback=self.var_model_fallback.get(),
            allow_restart_cs2=self.var_restart_cs2.get(),
        )

    def _append_log(self, text: str) -> None:
        self._full_log_chunks.append(text)
        self.log_box.configure(state=self.tk.NORMAL)
        self.log_box.insert(self.tk.END, text)
        self.log_box.see(self.tk.END)
        self.log_box.configure(state=self.tk.DISABLED)

    def _clear_log(self) -> None:
        self._full_log_chunks.clear()
        self.log_box.configure(state=self.tk.NORMAL)
        self.log_box.delete("1.0", self.tk.END)
        self.log_box.configure(state=self.tk.DISABLED)

    def _set_running(self, running: bool) -> None:
        btn_state = self.tk.DISABLED if running else self.tk.NORMAL
        for btn in self._action_buttons:
            btn.configure(state=btn_state)
        self.btn_cancel.configure(state=self.tk.NORMAL if running else self.tk.DISABLED)

    def _run_action(self, action: str) -> None:
        from tkinter import messagebox

        if self._proc is not None and self._proc.poll() is None:
            messagebox.showinfo("任务进行中", "当前已有 CLI 任务正在执行，请等待完成或点击中止。")
            return

        cfg = self._current_config()
        try:
            cmd = build_cli_command(action, cfg)
        except ValueError as exc:
            messagebox.showwarning("参数未就绪", str(exc))
            return

        self._set_running(True)
        self.var_status.set(f"正在执行：{action} ...")
        self._append_log(f"\n$ {' '.join(cmd)}\n")
        threading.Thread(target=self._worker_subprocess, args=(action, cmd), daemon=True).start()

    def _worker_subprocess(self, action: str, cmd: list[str]) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
            self._proc = proc
            if proc.stdout is not None:
                for line in proc.stdout:
                    self._log_queue.put(("log", line))
            rc = proc.wait()
            self._log_queue.put(("done", f"{action}:{rc}"))
        except Exception as exc:  # noqa: BLE001
            self._log_queue.put(("log", f"[ERROR] 子进程启动失败：{exc}\n"))
            self._log_queue.put(("done", f"{action}:1"))
        finally:
            self._proc = None

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._log_queue.get_nowait()
                if kind == "env":
                    self.var_env_badge.set(payload)
                elif kind == "log":
                    self._append_log(payload)
                elif kind == "done":
                    act, rc_str = payload.split(":", 1)
                    rc = int(rc_str)
                    self._set_running(False)
                    found = detect_report_html_path("".join(self._full_log_chunks), self.var_out.get())
                    if found:
                        self._last_report_html = found
                    if rc == 0:
                        self.var_status.set(f"完成：{act}（退出码 0）")
                    else:
                        self.var_status.set(f"失败或已中止：{act}（退出码 {rc}）")
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _cancel_task(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                self._append_log("\n[GUI] 已发送中止信号...\n")
            except Exception as exc:  # noqa: BLE001
                self._append_log(f"\n[GUI] 中止失败：{exc}\n")

    def _open_report(self) -> None:
        from tkinter import messagebox

        target = self._last_report_html or detect_report_html_path(
            "".join(self._full_log_chunks), self.var_out.get()
        )
        if not target or not target.exists():
            messagebox.showinfo("暂无报告", "尚未检测到已生成的 HTML 报告，请先运行 Inspect 或 Benchmark。")
            return
        webbrowser.open(target.resolve().as_uri())

    def _on_close(self) -> None:
        self._cancel_task()
        self.root.destroy()


def launch_gui(
    *,
    initial_map: Path | None = None,
    initial_addon: str | None = None,
) -> int:
    """Start the native tkinter GUI shell."""
    import tkinter as tk

    root = tk.Tk()
    Cs2PortGuiApp(root, initial_map=initial_map, initial_addon=initial_addon)
    root.mainloop()
    return 0


def main() -> None:
    """Console script entrypoint for `cs2port-gui`."""
    raise SystemExit(launch_gui())
