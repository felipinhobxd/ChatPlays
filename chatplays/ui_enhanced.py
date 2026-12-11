import copy
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from . import __version__
from .app import ChatPlaysApp
from .commands import CommandRegistry
from .config import DEFAULT_CONFIG, ConfigError, load_config, read_config, save_config
from .profiles import ProfileError
from .target import TargetResolver, WindowInfo, list_open_windows, normalize_path

_ACTION_TYPES = ("key", "mouse_button", "mouse_move")

# Modern color scheme
COLORS = {
    "light": {
        "bg": "#f5f5f5",
        "fg": "#1a1a2e",
        "accent": "#4a90d9",
        "accent_hover": "#3a7bc8",
        "success": "#28a745",
        "warning": "#ffc107",
        "error": "#dc3545",
        "card_bg": "#ffffff",
        "border": "#dee2e6",
        "input_bg": "#ffffff",
        "input_fg": "#212529",
        "log_bg": "#1e1e1e",
        "log_fg": "#d4d4d4",
        "log_info": "#4a90d9",
        "log_warning": "#ffc107",
        "log_error": "#dc3545",
        "log_success": "#28a745",
        "tab_bg": "#e9ecef",
        "tab_selected": "#4a90d9",
        "tab_fg": "#495057",
        "tab_selected_fg": "#ffffff",
    },
    "dark": {
        "bg": "#1e1e2e",
        "fg": "#cdd6f4",
        "accent": "#89b4fa",
        "accent_hover": "#74c7ec",
        "success": "#a6e3a1",
        "warning": "#f9e2af",
        "error": "#f38ba8",
        "card_bg": "#282838",
        "border": "#45475a",
        "input_bg": "#313244",
        "input_fg": "#cdd6f4",
        "log_bg": "#11111b",
        "log_fg": "#cdd6f4",
        "log_info": "#89b4fa",
        "log_warning": "#f9e2af",
        "log_error": "#f38ba8",
        "log_success": "#a6e3a1",
        "tab_bg": "#313244",
        "tab_selected": "#89b4fa",
        "tab_fg": "#a6adc8",
        "tab_selected_fg": "#1e1e2e",
    },
}


def _command_target(spec: dict[str, Any]) -> tuple[str, str]:
    if "key" in spec:
        return "key", str(spec["key"])
    if "mouse_button" in spec:
        return "mouse_button", str(spec["mouse_button"])
    move = spec.get("mouse_move")
    if isinstance(move, list) and len(move) == 2:
        return "mouse_move", f"{move[0]},{move[1]}"
    return "key", ""


def _parse_target(action_type: str, target: str) -> dict[str, Any]:
    target = target.strip()
    if action_type == "key":
        if not target:
            raise ValueError("Informe uma tecla, por exemplo: w, space, up ou shift+f5.")
        return {"key": target}
    if action_type == "mouse_button":
        button = target.lower()
        if button not in {"left", "right", "middle"}:
            raise ValueError("Botão do mouse deve ser left, right ou middle.")
        return {"mouse_button": button}
    if action_type == "mouse_move":
        parts = [part.strip() for part in target.split(",")]
        if len(parts) != 2:
            raise ValueError("Movimento do mouse deve ser dx,dy. Exemplo: 80,0.")
        return {"mouse_move": [int(parts[0]), int(parts[1])]}
    raise ValueError("Tipo de ação inválido.")


class ToolTip:
    """Simple tooltip for widgets."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self.tooltip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _event: tk.Event) -> None:
        if self.tooltip:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        self.tooltip = tk.Toplevel(self.widget)
        self.tooltip.wm_overrideredirect(True)
        self.tooltip.wm_geometry(f"+{x}+{y}")
        label = ttk.Label(self.tooltip, text=self.text, padding=(8, 4), background="#333", foreground="#fff")
        label.pack()

    def _hide(self, _event: tk.Event) -> None:
        if self.tooltip:
            self.tooltip.destroy()
            self.tooltip = None


class ChatPlaysUI:
    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.root = tk.Tk()
        self.root.title(f"ChatPlays {__version__}")
        self.root.minsize(1000, 720)
        self.root.geometry("1150x800")

        # Theme support
        self.current_theme = "dark"
        self.colors = COLORS[self.current_theme]

        # State
        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()  # (level, message)
        self.worker: threading.Thread | None = None
        self.stop_event: threading.Event | None = None
        self.commands: dict[str, dict[str, Any]] = {}
        self.selected_command: str | None = None
        self.open_windows: dict[str, WindowInfo] = {}
        self.selected_window: WindowInfo | None = None
        self._window_geometry = "1150x800+100+100"

        self._load_config()
        self._setup_styles()
        self._build_ui()
        self._refresh_command_table()
        self._set_status("Parado", running=False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_log_queue)
        self.root.after(150, self._refresh_targets)

        # Bind keyboard shortcuts
        self._bind_shortcuts()

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")

        # Configure colors
        c = self.colors
        style.configure(".", background=c["bg"], foreground=c["fg"], font=("Segoe UI", 10))
        style.configure("TFrame", background=c["bg"])
        style.configure("TLabel", background=c["bg"], foreground=c["fg"])
        style.configure("TLabelframe", background=c["card_bg"], bordercolor=c["border"])
        style.configure("TLabelframe.Label", background=c["card_bg"], foreground=c["fg"], font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(12, 6), font=("Segoe UI", 10))
        style.map("TButton", background=[("active", c["accent_hover"]), ("!disabled", c["accent"])], foreground=[("!disabled", "#ffffff")])
        style.configure("Accent.TButton", background=c["accent"], foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", c["accent_hover"])])
        style.configure("Danger.TButton", background=c["error"], foreground="#ffffff")
        style.map("Danger.TButton", background=[("active", "#c82333")])
        style.configure("Success.TButton", background=c["success"], foreground="#ffffff")
        style.map("Success.TButton", background=[("active", "#218838")])
        style.configure("TEntry", fieldbackground=c["input_bg"], foreground=c["input_fg"], bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"])
        style.configure("TCombobox", fieldbackground=c["input_bg"], foreground=c["input_fg"], background=c["input_bg"], bordercolor=c["border"])
        style.configure("Treeview", background=c["input_bg"], foreground=c["input_fg"], fieldbackground=c["input_bg"], bordercolor=c["border"], rowheight=28)
        style.map("Treeview", background=[("selected", c["accent"])], foreground=[("selected", "#ffffff")])
        style.configure("Treeview.Heading", background=c["tab_bg"], foreground=c["tab_fg"], font=("Segoe UI", 10, "bold"), bordercolor=c["border"])
        style.configure("TNotebook", background=c["bg"], borderwidth=0)
        style.configure("TNotebook.Tab", background=c["tab_bg"], foreground=c["tab_fg"], padding=(16, 8), font=("Segoe UI", 10))
        style.map("TNotebook.Tab", background=[("selected", c["tab_selected"])], foreground=[("selected", c["tab_selected_fg"])])
        style.configure("TSeparator", background=c["border"])
        style.configure("Horizontal.TProgressbar", background=c["accent"], troughcolor=c["card_bg"])
        style.configure("TCheckbutton", background=c["bg"], foreground=c["fg"])
        style.configure("TRadiobutton", background=c["bg"], foreground=c["fg"])

        # Configure root
        self.root.configure(background=c["bg"])

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-s>", lambda _e: self._save_config())
        self.root.bind("<Control-n>", lambda _e: self._new_command())
        self.root.bind("<Delete>", lambda _e: self._remove_command())
        self.root.bind("<F5>", lambda _e: self._refresh_targets())
        self.root.bind("<Control-Return>", lambda _e: self._start() if self.start_button["state"] == "normal" else None)
        self.root.bind("<Escape>", lambda _e: self._stop() if self.stop_button["state"] == "normal" else None)

    def _load_config(self) -> None:
        if not self.config_path.exists():
            save_config(self.config_path, copy.deepcopy(DEFAULT_CONFIG))
        try:
            self.config = read_config(self.config_path)
        except ConfigError as exc:
            messagebox.showwarning(
                "Configuração inválida",
                f"Não foi possível ler config.json:\n\n{exc}\n\nOs padrões serão usados.",
            )
            self.config = copy.deepcopy(DEFAULT_CONFIG)
        self.commands = copy.deepcopy(self.config.get("commands", DEFAULT_CONFIG["commands"]))

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        # Header
        header = ttk.Frame(self.root, padding=(16, 14, 16, 10))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)

        title_frame = ttk.Frame(header)
        title_frame.grid(row=0, column=0, sticky="w")
        ttk.Label(title_frame, text="ChatPlays", font=("Segoe UI", 22, "bold"), foreground=self.colors["accent"]).pack(side="left")
        ttk.Label(title_frame, text=f"v{__version__}", font=("Segoe UI", 10), foreground=self.colors["tab_fg"]).pack(side="left", padx=(8, 0), pady=(8, 0))

        ttk.Label(
            header,
            text="Conecte o chat da Twitch/YouTube e controle seu jogo com comandos personalizados.",
            font=("Segoe UI", 10),
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        self.status_var = tk.StringVar()
        status_label = ttk.Label(header, textvariable=self.status_var, font=("Segoe UI", 10, "bold"))
        status_label.grid(row=0, column=1, rowspan=2, sticky="e")

        # Notebook
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 12))

        self.target_tab = ttk.Frame(self.notebook, padding=16)
        self.profiles_tab = ttk.Frame(self.notebook, padding=16)
        self.connections_tab = ttk.Frame(self.notebook, padding=16)
        self.commands_tab = ttk.Frame(self.notebook, padding=12)
        self.advanced_tab = ttk.Frame(self.notebook, padding=16)
        self.log_tab = ttk.Frame(self.notebook, padding=12)

        self.notebook.add(self.target_tab, text="  🎮  Jogo / Alvo  ")
        self.notebook.add(self.profiles_tab, text="  📋  Perfis  ")
        self.notebook.add(self.connections_tab, text="  🔗  Conexões  ")
        self.notebook.add(self.commands_tab, text="  ⌨️  Comandos  ")
        self.notebook.add(self.advanced_tab, text="  ⚙️  Avançado  ")
        self.notebook.add(self.log_tab, text="  📜  Log  ")

        self._build_target_tab()
        self._build_profiles_tab()
        self._build_connections_tab()
        self._build_commands_tab()
        self._build_advanced_tab()
        self._build_log_tab()
        self._build_footer()

    # ==================== TARGET TAB ====================
    def _build_target_tab(self) -> None:
        tab = self.target_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(3, weight=1)
        target = self.config.get("target", {})

        # Header
        ttk.Label(tab, text="Onde o chat pode controlar?", font=("Segoe UI", 14, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(
            tab,
            text="As teclas e o mouse são enviados diretamente à janela escolhida. OBS, navegador e outros programas não recebem esses comandos.",
            wraplength=1000,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(6, 14))

        # Mode selection
        mode_frame = ttk.LabelFrame(tab, text="Modo de alvo", padding=12)
        mode_frame.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        mode_frame.columnconfigure(1, weight=1)

        self.target_mode_var = tk.StringVar(value=str(target.get("mode", "program")))
        ttk.Radiobutton(
            mode_frame,
            text="🖥️  Programa/jogo já aberto",
            variable=self.target_mode_var,
            value="program",
            command=self._on_mode_change,
        ).grid(row=0, column=0, sticky="w", padx=(0, 24))
        ttk.Radiobutton(
            mode_frame,
            text="🎮  Emulador + ROM",
            variable=self.target_mode_var,
            value="emulator",
            command=self._on_mode_change,
        ).grid(row=0, column=1, sticky="w")

        # Body with paned window
        body = ttk.Panedwindow(tab, orient="vertical")
        body.grid(row=3, column=0, sticky="nsew")

        # Program section
        programs = ttk.LabelFrame(body, text="Programa ou jogo aberto", padding=12)
        programs.columnconfigure(0, weight=1)
        programs.rowconfigure(1, weight=1)
        body.add(programs, weight=3)

        program_bar = ttk.Frame(programs)
        program_bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        program_bar.columnconfigure(0, weight=1)
        ttk.Label(
            program_bar,
            text="Para Minecraft, escolha a janela do jogo (normalmente javaw.exe), não o launcher.",
        ).grid(row=0, column=0, sticky="w")
        ttk.Button(program_bar, text="🔄 Atualizar lista", command=self._refresh_targets, style="Accent.TButton").grid(row=0, column=1, padx=(8, 0))

        columns = ("title", "process", "pid", "exe")
        self.target_tree = ttk.Treeview(
            programs,
            columns=columns,
            show="headings",
            selectmode="browse",
            height=10,
        )
        for column, heading, width in (
            ("title", "Título da Janela", 350),
            ("process", "Processo", 140),
            ("pid", "PID", 80),
            ("exe", "Caminho do Executável", 450),
        ):
            self.target_tree.heading(column, text=heading)
            self.target_tree.column(column, width=width, anchor="w")
        self.target_tree.grid(row=1, column=0, sticky="nsew")
        target_scroll = ttk.Scrollbar(programs, orient="vertical", command=self.target_tree.yview)
        target_scroll.grid(row=1, column=1, sticky="ns")
        self.target_tree.configure(yscrollcommand=target_scroll.set)
        self.target_tree.bind("<<TreeviewSelect>>", self._on_target_selected)

        self.selected_target_var = tk.StringVar(value="Nenhum programa selecionado")
        ttk.Label(programs, textvariable=self.selected_target_var, font=("Segoe UI", 9)).grid(row=2, column=0, sticky="w", pady=(8, 0))

        # Emulator section
        emulator = ttk.LabelFrame(body, text="Emulador + ROM", padding=12)
        emulator.columnconfigure(1, weight=1)
        body.add(emulator, weight=2)

        self.emulator_var = tk.StringVar(value=str(target.get("emulator_exe", "")))
        self.rom_var = tk.StringVar(value=str(target.get("rom", "")))

        ttk.Label(emulator, text="Emulador (.exe)").grid(row=0, column=0, sticky="w")
        emu_entry = ttk.Entry(emulator, textvariable=self.emulator_var)
        emu_entry.grid(row=0, column=1, sticky="ew", padx=8)
        ToolTip(emu_entry, "Caminho para o executável do emulador (ex: visualboyadvance-m.exe)")
        ttk.Button(emulator, text="Procurar...", command=self._browse_emulator).grid(row=0, column=2)

        ttk.Label(emulator, text="ROM / Jogo").grid(row=1, column=0, sticky="w", pady=(10, 0))
        rom_entry = ttk.Entry(emulator, textvariable=self.rom_var)
        rom_entry.grid(row=1, column=1, sticky="ew", padx=8, pady=(10, 0))
        ToolTip(rom_entry, "Caminho para o arquivo da ROM/jogo (ex: Pokemon.gba)")
        ttk.Button(emulator, text="Procurar...", command=self._browse_rom).grid(row=1, column=2, pady=(10, 0))

        ttk.Label(
            emulator,
            text="Exemplo: visualboyadvance-m.exe + PK EMR (PT-BR).gba. Ao iniciar, o ChatPlays abre o emulador com a ROM e controla somente essa janela.",
            wraplength=950,
            justify="left",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))

        # Security note
        security_frame = ttk.Frame(tab)
        security_frame.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        security_frame.columnconfigure(0, weight=1)
        ttk.Separator(security_frame).grid(row=0, column=0, sticky="ew")
        ttk.Label(
            security_frame,
            text="🔒 Segurança: se a janela selecionada fechar ou não for encontrada, o comando é ignorado. O ChatPlays nunca troca automaticamente para o teclado global do Windows.",
            font=("Segoe UI", 9),
            foreground=self.colors["warning"],
            wraplength=1000,
        ).grid(row=1, column=0, sticky="w", pady=(8, 0))

    def _on_mode_change(self) -> None:
        # Switch paned window weights or visibility if needed
        pass

    def _browse_emulator(self) -> None:
        path = filedialog.askopenfilename(
            title="Selecione o executável do emulador",
            filetypes=[("Executáveis do Windows", "*.exe"), ("Todos os arquivos", "*.*")],
        )
        if path:
            self.target_mode_var.set("emulator")
            self.emulator_var.set(path)

    def _browse_rom(self) -> None:
        path = filedialog.askopenfilename(
            title="Selecione a ROM / jogo",
            filetypes=[
                ("ROMs", "*.gba *.gb *.gbc *.nds *.n64 *.z64 *.sfc *.smc *.nes *.iso *.cue"),
                ("Todos os arquivos", "*.*"),
            ],
        )
        if path:
            self.target_mode_var.set("emulator")
            self.rom_var.set(path)

    def _refresh_targets(self) -> None:
        saved = self.config.get("target", {})
        saved_pid = int(saved.get("pid") or 0)
        saved_exe = normalize_path(saved.get("exe"))
        current_pid = self.selected_window.pid if self.selected_window else saved_pid
        current_exe = normalize_path(self.selected_window.exe) if self.selected_window else saved_exe

        for item in self.target_tree.get_children():
            self.target_tree.delete(item)
        self.open_windows.clear()

        for window in list_open_windows():
            item_id = str(window.hwnd)
            self.open_windows[item_id] = window
            self.target_tree.insert(
                "",
                "end",
                iid=item_id,
                values=(window.title, window.process, window.pid, window.exe),
            )
            if window.pid == current_pid or (current_exe and window.exe and normalize_path(window.exe) == current_exe):
                self.target_tree.selection_set(item_id)
                self.target_tree.see(item_id)
                self.selected_window = window
                self.selected_target_var.set(window.label)

        if not self.open_windows:
            self.selected_target_var.set("Nenhuma janela aberta encontrada.")

    def _on_target_selected(self, _event: tk.Event) -> None:
        selected = self.target_tree.selection()
        if not selected:
            return
        window = self.open_windows.get(selected[0])
        if not window:
            return
        self.selected_window = window
        self.target_mode_var.set("program")
        self.selected_target_var.set(window.label)

    # ==================== PROFILES TAB ====================
    def _build_profiles_tab(self) -> None:
        tab = self.profiles_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)

        ttk.Label(tab, text="Perfis de jogo", font=("Segoe UI", 14, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(
            tab,
            text="Salve alvo, comandos e ajustes de gameplay por jogo. Twitch e YouTube não fazem parte do perfil, então suas conexões continuam iguais ao trocar de jogo.",
            wraplength=1000,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(6, 14))

        # Profile list
        list_frame = ttk.LabelFrame(tab, text="Perfis disponíveis", padding=10)
        list_frame.grid(row=2, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        self.profile_tree = ttk.Treeview(
            list_frame,
            columns=("name", "kind"),
            show="headings",
            selectmode="browse",
            height=14,
        )
        self.profile_tree.heading("name", text="Nome do Perfil")
        self.profile_tree.heading("kind", text="Tipo")
        self.profile_tree.column("name", width=500, anchor="w")
        self.profile_tree.column("kind", width=200, anchor="w")
        self.profile_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.profile_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.profile_tree.configure(yscrollcommand=scrollbar.set)
        self.profile_tree.bind("<<TreeviewSelect>>", self._on_profile_selected)

        # Editor
        editor = ttk.LabelFrame(tab, text="Ações do perfil", padding=12)
        editor.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        editor.columnconfigure(1, weight=1)

        self.profile_name_var = tk.StringVar()
        ttk.Label(editor, text="Nome:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(editor, textvariable=self.profile_name_var).grid(row=0, column=1, sticky="ew", padx=(0, 16))

        buttons = ttk.Frame(editor)
        buttons.grid(row=0, column=2, sticky="e")
        ttk.Button(buttons, text="✅ Aplicar", command=self._apply_selected_profile, style="Success.TButton").pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="💾 Salvar configuração atual", command=self._save_current_profile).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="🗑️ Excluir", command=self._delete_selected_profile, style="Danger.TButton").pack(side="left")

        self.profile_file_var = tk.StringVar(value=f"Arquivo: profiles.json (ao lado de {self.config_path.name})")
        ttk.Label(editor, textvariable=self.profile_file_var, font=("Segoe UI", 8), foreground=self.colors["tab_fg"]).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(10, 0)
        )
        ttk.Label(
            editor,
            text="Os modelos Minecraft e Pokémon/Emulador não possuem caminho de executável/ROM. Aplique o modelo, escolha o jogo real em Jogo/Alvo e salve.",
            font=("Segoe UI", 8),
            foreground=self.colors["tab_fg"],
            wraplength=1000,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        # Import profiles module
        from .profiles import (
            BUILTIN_PROFILES,
            load_profiles,
            load_user_profiles,
            profile_from_config,
            profile_path,
            save_profiles,
        )
        self._profile_modules = {
            "BUILTIN_PROFILES": BUILTIN_PROFILES,
            "load_profiles": load_profiles,
            "load_user_profiles": load_user_profiles,
            "profile_from_config": profile_from_config,
            "profile_path": profile_path,
            "save_profiles": save_profiles,
        }

        self._load_profiles_for_ui()
        self._refresh_profile_table()

    def _load_profiles_for_ui(self) -> None:
        path = self._profile_modules["profile_path"](self.config_path)
        try:
            self.user_profiles = self._profile_modules["load_user_profiles"](path)
            self.profiles = self._profile_modules["load_profiles"](path)
        except OSError as exc:
            self.user_profiles = {}
            self.profiles = copy.deepcopy(self._profile_modules["BUILTIN_PROFILES"])
            messagebox.showwarning(
                "Perfis não puderam ser carregados",
                f"{exc}\n\nOs modelos internos continuarão disponíveis.",
            )

    def _refresh_profile_table(self, selected: str | None = None) -> None:
        for item in self.profile_tree.get_children():
            self.profile_tree.delete(item)
        for name in sorted(self.profiles, key=str.casefold):
            if name in self.user_profiles:
                kind = "Personalizado"
            else:
                kind = "Modelo interno"
            self.profile_tree.insert("", "end", iid=name, values=(name, kind))
        if selected and selected in self.profiles:
            self.profile_tree.selection_set(selected)
            self.profile_tree.see(selected)
            self.profile_name_var.set(selected)

    def _on_profile_selected(self, _event: tk.Event) -> None:
        selected = self.profile_tree.selection()
        if selected:
            self.profile_name_var.set(selected[0])

    def _profile_change_allowed(self) -> bool:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("ChatPlays em execução", "Pare o ChatPlays antes de trocar perfis.")
            return False
        return True

    def _apply_selected_profile(self) -> None:
        if not self._profile_change_allowed():
            return
        selected = self.profile_tree.selection()
        name = selected[0] if selected else self.profile_name_var.get().strip()
        profile = self.profiles.get(name)
        if not profile:
            messagebox.showerror("Perfil não encontrado", "Selecione um perfil válido.")
            return

        current = copy.deepcopy(self.config)
        current["stream"] = {
            "twitch_channel": self.twitch_var.get().strip(),
            "youtube_channel_id": self.youtube_id_var.get().strip(),
            "youtube_stream_url": self.youtube_url_var.get().strip(),
        }
        self.config = self._profile_modules["apply_profile"](current, profile)
        target = self.config.get("target", {})
        self.target_mode_var.set(str(target.get("mode", "program")))
        self.emulator_var.set(str(target.get("emulator_exe", "")))
        self.rom_var.set(str(target.get("rom", "")))
        self.selected_window = None

        self.commands = copy.deepcopy(self.config.get("commands", {}))
        self._new_command()
        self._refresh_command_table()
        self.countdown_var.set(str(self.config.get("countdown_seconds", 5)))
        queue_cfg = self.config.get("queue", {})
        input_cfg = self.config.get("input", {})
        self.message_rate_var.set(str(queue_cfg.get("message_rate", 0.35)))
        self.max_length_var.set(str(queue_cfg.get("max_length", 20)))
        self.default_press_var.set(str(input_cfg.get("default_press_seconds", 0.08)))
        self._refresh_targets()
        self._append_log("success", f"Perfil '{name}' aplicado. Conexões da live foram preservadas.")

    def _save_current_profile(self) -> None:
        if not self._profile_change_allowed():
            return
        name = self.profile_name_var.get().strip()
        if not name:
            messagebox.showerror("Nome obrigatório", "Informe um nome para o perfil.")
            return
        if name in self.profiles and not messagebox.askyesno(
            "Sobrescrever perfil", f"Sobrescrever o perfil '{name}' com a configuração atual?"
        ):
            return
        try:
            config = self._build_config()
            self.user_profiles[name] = self._profile_modules["profile_from_config"](config)
            self._profile_modules["save_profiles"](self._profile_modules["profile_path"](self.config_path), self.user_profiles)
            self.profiles = self._profile_modules["load_profiles"](self._profile_modules["profile_path"](self.config_path))
        except (OSError, TypeError, ValueError, ProfileError) as exc:
            messagebox.showerror("Não foi possível salvar o perfil", str(exc))
            return
        self._refresh_profile_table(selected=name)
        self._append_log("success", f"Perfil '{name}' salvo em profiles.json.")

    def _delete_selected_profile(self) -> None:
        if not self._profile_change_allowed():
            return
        selected = self.profile_tree.selection()
        name = selected[0] if selected else self.profile_name_var.get().strip()
        if name not in self.user_profiles:
            messagebox.showinfo(
                "Modelo interno",
                "Esse é um modelo interno. Ele não é apagado; salve uma versão personalizada se quiser alterá-lo.",
            )
            return
        if not messagebox.askyesno("Excluir perfil", f"Excluir o perfil personalizado '{name}'?"):
            return
        try:
            self.user_profiles.pop(name, None)
            self._profile_modules["save_profiles"](self._profile_modules["profile_path"](self.config_path), self.user_profiles)
            self.profiles = self._profile_modules["load_profiles"](self._profile_modules["profile_path"](self.config_path))
        except OSError as exc:
            messagebox.showerror("Não foi possível excluir o perfil", str(exc))
            return
        self.profile_name_var.set("")
        self._refresh_profile_table()
        self._append_log("warning", f"Perfil personalizado '{name}' excluído.")

    # ==================== CONNECTIONS TAB ====================
    def _build_connections_tab(self) -> None:
        tab = self.connections_tab
        tab.columnconfigure(1, weight=1)
        stream = self.config["stream"]

        self.twitch_var = tk.StringVar(value=str(stream.get("twitch_channel", "")))
        self.youtube_id_var = tk.StringVar(value=str(stream.get("youtube_channel_id", "")))
        self.youtube_url_var = tk.StringVar(value=str(stream.get("youtube_stream_url", "")))

        # Twitch section
        twitch_frame = ttk.LabelFrame(tab, text="Twitch", padding=16)
        twitch_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 16))
        twitch_frame.columnconfigure(1, weight=1)

        ttk.Label(twitch_frame, text="Nome do canal").grid(row=0, column=0, sticky="w", padx=(0, 12))
        twitch_entry = ttk.Entry(twitch_frame, textvariable=self.twitch_var, font=("Segoe UI", 11))
        twitch_entry.grid(row=0, column=1, sticky="ew")
        ToolTip(twitch_entry, "Nome do canal da Twitch (ex: sindromegames). Não precisa de OAuth para ler o chat público.")

        ttk.Label(
            twitch_frame,
            text="Exemplo: sindromegames. Não precisa de OAuth para ler o chat público.",
            font=("Segoe UI", 9),
            foreground=self.colors["tab_fg"],
        ).grid(row=1, column=1, sticky="w", pady=(6, 0))

        # YouTube section
        youtube_frame = ttk.LabelFrame(tab, text="YouTube Live", padding=16)
        youtube_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 16))
        youtube_frame.columnconfigure(1, weight=1)

        ttk.Label(youtube_frame, text="Channel ID").grid(row=0, column=0, sticky="w", padx=(0, 12))
        yt_id_entry = ttk.Entry(youtube_frame, textvariable=self.youtube_id_var)
        yt_id_entry.grid(row=0, column=1, sticky="ew")
        ToolTip(yt_id_entry, "ID do canal do YouTube (encontrável na URL do canal ou nas configurações avançadas)")

        ttk.Label(youtube_frame, text="URL da live").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=(10, 0))
        yt_url_entry = ttk.Entry(youtube_frame, textvariable=self.youtube_url_var)
        yt_url_entry.grid(row=1, column=1, sticky="ew", pady=(10, 0))
        ToolTip(yt_url_entry, "URL completa da live do YouTube (ex: https://youtube.com/watch?v=...)")

        ttk.Label(
            youtube_frame,
            text="Você pode preencher o Channel ID ou colar a URL da live. Twitch e YouTube podem funcionar juntos.",
            font=("Segoe UI", 9),
            foreground=self.colors["tab_fg"],
            wraplength=800,
        ).grid(row=2, column=1, sticky="w", pady=(6, 0))

        # Connection status
        status_frame = ttk.LabelFrame(tab, text="Status das conexões", padding=16)
        status_frame.grid(row=2, column=0, columnspan=2, sticky="ew")
        status_frame.columnconfigure(1, weight=1)

        self.twitch_status_var = tk.StringVar(value="⭕ Desconectado")
        self.youtube_status_var = tk.StringVar(value="⭕ Desconectado")

        ttk.Label(status_frame, text="Twitch:").grid(row=0, column=0, sticky="w")
        ttk.Label(status_frame, textvariable=self.twitch_status_var, font=("Segoe UI", 10, "bold")).grid(row=0, column=1, sticky="w", padx=(12, 0))

        ttk.Label(status_frame, text="YouTube:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Label(status_frame, textvariable=self.youtube_status_var, font=("Segoe UI", 10, "bold")).grid(row=1, column=1, sticky="w", padx=(12, 0), pady=(8, 0))

    # ==================== COMMANDS TAB ====================
    def _build_commands_tab(self) -> None:
        tab = self.commands_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        # Command list
        list_frame = ttk.LabelFrame(tab, text="Comandos configurados", padding=8)
        list_frame.grid(row=0, column=0, columnspan=2, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        columns = ("name", "type", "target", "aliases", "duration")
        self.command_tree = ttk.Treeview(
            list_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        headings = {
            "name": "Nome",
            "type": "Tipo",
            "target": "Tecla / Alvo",
            "aliases": "Comandos do Chat",
            "duration": "Duração (s)",
        }
        widths = {"name": 140, "type": 110, "target": 140, "aliases": 420, "duration": 100}
        for column in columns:
            self.command_tree.heading(column, text=headings[column])
            self.command_tree.column(column, width=widths[column], anchor="w")
        self.command_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.command_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.command_tree.configure(yscrollcommand=scrollbar.set)
        self.command_tree.bind("<<TreeviewSelect>>", self._on_command_selected)
        self.command_tree.bind("<Double-1>", lambda _e: self._edit_selected_command())

        # Editor
        editor = ttk.LabelFrame(tab, text="Editor de comando", padding=12)
        editor.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        editor.columnconfigure(1, weight=1)
        editor.columnconfigure(3, weight=1)

        self.command_name_var = tk.StringVar()
        self.command_type_var = tk.StringVar(value="key")
        self.command_target_var = tk.StringVar()
        self.command_aliases_var = tk.StringVar()
        self.command_duration_var = tk.StringVar()

        # Row 0: Name + Type
        ttk.Label(editor, text="Nome *").grid(row=0, column=0, sticky="w")
        name_entry = ttk.Entry(editor, textvariable=self.command_name_var)
        name_entry.grid(row=0, column=1, sticky="ew", padx=(8, 16))
        ToolTip(name_entry, "Nome interno do comando (ex: jump, click, forward)")

        ttk.Label(editor, text="Tipo *").grid(row=0, column=2, sticky="w")
        type_combo = ttk.Combobox(
            editor,
            textvariable=self.command_type_var,
            values=_ACTION_TYPES,
            state="readonly",
            width=14,
        )
        type_combo.grid(row=0, column=3, sticky="ew", padx=(8, 0))
        type_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_target_hint())

        # Row 1: Target + Duration
        ttk.Label(editor, text="Tecla / Alvo *").grid(row=1, column=0, sticky="w", pady=(10, 0))
        self.target_entry = ttk.Entry(editor, textvariable=self.command_target_var)
        self.target_entry.grid(row=1, column=1, sticky="ew", padx=(8, 16), pady=(10, 0))
        ToolTip(self.target_entry, "Tecla (w, space, shift+f5), botão (left/right/middle) ou movimento (dx,dy)")

        ttk.Label(editor, text="Duração (s)").grid(row=1, column=2, sticky="w", pady=(10, 0))
        dur_entry = ttk.Entry(editor, textvariable=self.command_duration_var, width=10)
        dur_entry.grid(row=1, column=3, sticky="w", padx=(8, 0), pady=(10, 0))
        ToolTip(dur_entry, "Duração do pressionamento em segundos (opcional, usa padrão se vazio)")

        # Row 2: Aliases
        ttk.Label(editor, text="Aliases *").grid(row=2, column=0, sticky="w", pady=(10, 0))
        alias_entry = ttk.Entry(editor, textvariable=self.command_aliases_var)
        alias_entry.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=(10, 0))
        ToolTip(alias_entry, "O que o chat deve digitar, separados por vírgula (ex: pular, jump, pulo)")

        # Hint label
        self.target_hint_var = tk.StringVar(value="Tecla: w, space, up, shift+f5 | Mouse: left, right, middle | Movimento: 80,0")
        ttk.Label(editor, textvariable=self.target_hint_var, font=("Segoe UI", 8), foreground=self.colors["tab_fg"]).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(8, 0)
        )

        # Buttons
        buttons = ttk.Frame(editor)
        buttons.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(12, 0))
        ttk.Button(buttons, text="➕ Novo", command=self._new_command).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="💾 Salvar", command=self._save_command, style="Accent.TButton").pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="✏️ Editar", command=self._edit_selected_command).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="🗑️ Remover", command=self._remove_command, style="Danger.TButton").pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="🔄 Restaurar padrões", command=self._reset_commands).pack(side="right")

    def _update_target_hint(self) -> None:
        action_type = self.command_type_var.get()
        hints = {
            "key": "Tecla: w, space, up, shift+f5, ctrl+1",
            "mouse_button": "Botão: left, right, middle",
            "mouse_move": "Movimento relativo: dx,dy (ex: 80,0 para direita, -80,0 para esquerda)",
        }
        self.target_hint_var.set(hints.get(action_type, ""))

    def _refresh_command_table(self) -> None:
        for item in self.command_tree.get_children():
            self.command_tree.delete(item)
        for name, spec in self.commands.items():
            action_type, target = _command_target(spec)
            aliases = ", ".join(str(alias) for alias in spec.get("aliases", []))
            duration = spec.get("duration", "")
            self.command_tree.insert(
                "",
                "end",
                iid=name,
                values=(name, action_type, target, aliases, duration),
            )

    def _on_command_selected(self, _event: tk.Event) -> None:
        selected = self.command_tree.selection()
        if not selected:
            return
        name = selected[0]
        spec = self.commands[name]
        action_type, target = _command_target(spec)
        self.selected_command = name
        self.command_name_var.set(name)
        self.command_type_var.set(action_type)
        self.command_target_var.set(target)
        self.command_aliases_var.set(", ".join(str(alias) for alias in spec.get("aliases", [])))
        self.command_duration_var.set(str(spec.get("duration", "")))
        self._update_target_hint()

    def _edit_selected_command(self) -> None:
        selected = self.command_tree.selection()
        if not selected:
            return
        self._on_command_selected(None)

    def _new_command(self) -> None:
        self.command_tree.selection_remove(self.command_tree.selection())
        self.selected_command = None
        self.command_name_var.set("")
        self.command_type_var.set("key")
        self.command_target_var.set("")
        self.command_aliases_var.set("")
        self.command_duration_var.set("")
        self._update_target_hint()
        self.command_name_var.set("")  # Focus will be set by user

    def _save_command(self, *, silent: bool = False) -> bool:
        try:
            name = self.command_name_var.get().strip()
            if not name:
                raise ValueError("Informe um nome para o comando.")
            spec = _parse_target(self.command_type_var.get(), self.command_target_var.get())
            aliases = [item.strip() for item in self.command_aliases_var.get().split(",") if item.strip()]
            if not aliases:
                raise ValueError("Informe pelo menos um alias (comando do chat).")
            spec["aliases"] = aliases
            duration_text = self.command_duration_var.get().strip()
            if duration_text:
                duration = float(duration_text.replace(",", "."))
                if duration <= 0:
                    raise ValueError("Duração precisa ser maior que zero.")
                spec["duration"] = duration

            old_name = self.selected_command
            if old_name and old_name != name:
                self.commands.pop(old_name, None)
            candidate = copy.deepcopy(self.commands)
            candidate[name] = spec
            CommandRegistry(candidate, float(self.default_press_var.get() or 0.08))
            self.commands = candidate
            self.selected_command = name
            self._refresh_command_table()
            self.command_tree.selection_set(name)
            self.command_tree.see(name)
            if not silent:
                self._append_log("success", f"Comando '{name}' salvo.")
            return True
        except (TypeError, ValueError) as exc:
            if not silent:
                messagebox.showerror("Comando inválido", str(exc))
            return False

    def _remove_command(self) -> None:
        selected = self.command_tree.selection()
        if not selected:
            return
        name = selected[0]
        if messagebox.askyesno("Remover comando", f"Remover '{name}'?"):
            self.commands.pop(name, None)
            self._new_command()
            self._refresh_command_table()

    def _reset_commands(self) -> None:
        if not messagebox.askyesno("Restaurar padrões", "Restaurar todos os comandos padrão?"):
            return
        self.commands = copy.deepcopy(DEFAULT_CONFIG["commands"])
        self._new_command()
        self._refresh_command_table()

    # ==================== ADVANCED TAB ====================
    def _build_advanced_tab(self) -> None:
        tab = self.advanced_tab
        tab.columnconfigure(1, weight=1)
        queue_cfg = self.config["queue"]
        input_cfg = self.config["input"]

        self.countdown_var = tk.StringVar(value=str(self.config.get("countdown_seconds", 5)))
        self.message_rate_var = tk.StringVar(value=str(queue_cfg.get("message_rate", 0.35)))
        self.max_length_var = tk.StringVar(value=str(queue_cfg.get("max_length", 20)))
        self.default_press_var = tk.StringVar(value=str(input_cfg.get("default_press_seconds", 0.08)))

        # Settings in a card
        card = ttk.LabelFrame(tab, text="Configurações avançadas", padding=16)
        card.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 16))
        card.columnconfigure(1, weight=1)

        fields = (
            ("Contagem antes de iniciar (s)", self.countdown_var, "Tempo de espera antes de começar a processar comandos"),
            ("Velocidade da fila / message rate (s)", self.message_rate_var, "Intervalo mínimo entre processamento de mensagens. Menor = mais rápido"),
            ("Máximo de mensagens na fila", self.max_length_var, "Limite de mensagens acumuladas. Mensagens antigas são descartadas"),
            ("Duração padrão de tecla (s)", self.default_press_var, "Duração padrão para pressionar teclas quando não especificada no comando"),
        )
        for row, (label, variable, tooltip) in enumerate(fields):
            ttk.Label(card, text=label).grid(row=row, column=0, sticky="w", pady=8, padx=(0, 12))
            entry = ttk.Entry(card, textvariable=variable, width=16)
            entry.grid(row=row, column=1, sticky="w", pady=8)
            ToolTip(entry, tooltip)

        # Info
        info_frame = ttk.LabelFrame(tab, text="Como funciona a fila de comandos", padding=16)
        info_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
        info_frame.columnconfigure(0, weight=1)
        ttk.Label(
            info_frame,
            text=(
                "Os comandos de chat continuam chegando normalmente, mas teclas e mouse são executados em uma fila única "
                "para evitar inputs simultâneos conflitantes. Use 'soltar' / 'release' para interromper um comando "
                "temporizado e limpar inputs antigos ainda pendentes."
            ),
            wraplength=1000,
            justify="left",
        ).grid(row=0, column=0, sticky="w")

        # Keyboard shortcuts help
        shortcuts_frame = ttk.LabelFrame(tab, text="Atalhos de teclado", padding=16)
        shortcuts_frame.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        shortcuts_frame.columnconfigure(0, weight=1)

        shortcuts = [
            ("Ctrl+S", "Salvar configuração"),
            ("Ctrl+N", "Novo comando"),
            ("Delete", "Remover comando selecionado"),
            ("F5", "Atualizar lista de janelas"),
            ("Ctrl+Enter", "Iniciar ChatPlays"),
            ("Escape", "Parar ChatPlays"),
        ]
        for i, (key, desc) in enumerate(shortcuts):
            ttk.Label(shortcuts_frame, text=key, font=("Segoe UI", 9, "bold"), foreground=self.colors["accent"]).grid(row=i, column=0, sticky="w", padx=(0, 16))
            ttk.Label(shortcuts_frame, text=desc, font=("Segoe UI", 9)).grid(row=i, column=1, sticky="w")

    # ==================== LOG TAB ====================
    def _build_log_tab(self) -> None:
        tab = self.log_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        # Toolbar
        toolbar = ttk.Frame(tab)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Button(toolbar, text="🗑️ Limpar", command=self._clear_log).pack(side="left")
        ttk.Button(toolbar, text="📋 Copiar", command=self._copy_log).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="💾 Salvar", command=self._save_log).pack(side="left", padx=(6, 0))
        self.auto_scroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(toolbar, text="Auto-scroll", variable=self.auto_scroll_var).pack(side="right")

        # Log text area with color tags
        self.log_text = tk.Text(
            tab,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            background=self.colors["log_bg"],
            foreground=self.colors["log_fg"],
            insertbackground=self.colors["log_fg"],
            selectbackground=self.colors["accent"],
            borderwidth=0,
            highlightthickness=1,
            highlightcolor=self.colors["accent"],
            highlightbackground=self.colors["border"],
        )
        self.log_text.grid(row=1, column=0, sticky="nsew")
        self.log_text.tag_configure("info", foreground=self.colors["log_info"])
        self.log_text.tag_configure("warning", foreground=self.colors["log_warning"])
        self.log_text.tag_configure("error", foreground=self.colors["log_error"])
        self.log_text.tag_configure("success", foreground=self.colors["log_success"])
        self.log_text.tag_configure("timestamp", foreground=self.colors["tab_fg"])

        scrollbar = ttk.Scrollbar(tab, orient="vertical", command=self.log_text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _copy_log(self) -> None:
        self.log_text.configure(state="normal")
        content = self.log_text.get("1.0", "end-1c")
        self.log_text.configure(state="disabled")
        if content:
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            self._append_log("info", "Log copiado para a área de transferência.")

    def _save_log(self) -> None:
        self.log_text.configure(state="normal")
        content = self.log_text.get("1.0", "end-1c")
        self.log_text.configure(state="disabled")
        if not content:
            return
        path = filedialog.asksaveasfilename(
            title="Salvar log",
            defaultextension=".txt",
            filetypes=[("Texto", "*.txt"), ("Todos", "*.*")],
        )
        if path:
            try:
                Path(path).write_text(content, encoding="utf-8")
                self._append_log("success", f"Log salvo em {path}")
            except OSError as exc:
                messagebox.showerror("Erro ao salvar", str(exc))

    # ==================== FOOTER ====================
    def _build_footer(self) -> None:
        footer = ttk.Frame(self.root, padding=(16, 0, 16, 16))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)

        ttk.Label(footer, text=f"Config: {self.config_path}", font=("Segoe UI", 8), foreground=self.colors["tab_fg"]).grid(row=0, column=0, sticky="w")

        # Config file buttons
        config_btns = ttk.Frame(footer)
        config_btns.grid(row=0, column=1, padx=(8, 0))
        ttk.Button(config_btns, text="💾 Salvar", command=self._save_config).pack(side="left", padx=(0, 6))
        ttk.Button(config_btns, text="📂 Abrir pasta", command=self._open_config_folder).pack(side="left")

        # Main action buttons
        action_btns = ttk.Frame(footer)
        action_btns.grid(row=0, column=2)
        self.stop_button = ttk.Button(action_btns, text="⏹ Parar", command=self._stop, style="Danger.TButton", state="disabled", width=14)
        self.stop_button.pack(side="left", padx=(0, 8))
        self.start_button = ttk.Button(action_btns, text="▶ Iniciar", command=self._start, style="Success.TButton", width=14)
        self.start_button.pack(side="left")

    def _open_config_folder(self) -> None:
        import subprocess
        subprocess.Popen(f'explorer /select,"{self.config_path}"')

    # ==================== CONFIG BUILDING ====================
    def _target_config(self) -> dict[str, Any]:
        mode = self.target_mode_var.get().strip().lower()
        if mode == "emulator":
            emulator = normalize_path(self.emulator_var.get())
            rom = normalize_path(self.rom_var.get())
            target = {
                "mode": "emulator",
                "pid": 0,
                "title": "",
                "process": Path(emulator).name if emulator else "",
                "exe": emulator,
                "emulator_exe": emulator,
                "rom": rom,
            }
            TargetResolver(target).validate()
            return target

        if mode != "program":
            raise ValueError("Escolha Programa/jogo já aberto ou Emulador + ROM.")

        if self.selected_window:
            window = self.selected_window
            target = {
                "mode": "program",
                "pid": window.pid,
                "title": window.title,
                "process": window.process,
                "exe": window.exe,
                "emulator_exe": self.emulator_var.get().strip(),
                "rom": self.rom_var.get().strip(),
            }
        else:
            saved = self.config.get("target", {})
            target = {
                "mode": "program",
                "pid": int(saved.get("pid") or 0),
                "title": str(saved.get("title") or ""),
                "process": str(saved.get("process") or ""),
                "exe": normalize_path(saved.get("exe")),
                "emulator_exe": self.emulator_var.get().strip(),
                "rom": self.rom_var.get().strip(),
            }
        TargetResolver(target).validate()
        return target

    def _build_config(self) -> dict[str, Any]:
        if self.command_name_var.get().strip() and not self._save_command(silent=True):
            raise ValueError("Existe um comando inválido no editor.")
        countdown = int(self.countdown_var.get())
        message_rate = float(self.message_rate_var.get().replace(",", "."))
        max_length = int(self.max_length_var.get())
        default_press = float(self.default_press_var.get().replace(",", "."))
        if min(countdown, max_length) < 0 or message_rate < 0 or default_press <= 0:
            raise ValueError("Os valores avançados precisam ser positivos.")
        if max_length < 1:
            raise ValueError("Fila precisa ser pelo menos 1.")

        return {
            "stream": {
                "twitch_channel": self.twitch_var.get().strip(),
                "youtube_channel_id": self.youtube_id_var.get().strip(),
                "youtube_stream_url": self.youtube_url_var.get().strip(),
            },
            "target": self._target_config(),
            "countdown_seconds": countdown,
            "queue": {
                "message_rate": message_rate,
                "max_length": max_length,
            },
            "input": {"default_press_seconds": default_press},
            "commands": copy.deepcopy(self.commands),
        }

    def _save_config(self, *, notify: bool = True) -> bool:
        try:
            config = self._build_config()
            CommandRegistry(config["commands"], config["input"]["default_press_seconds"])
            save_config(self.config_path, config)
            self.config = config
            if notify:
                self._append_log("success", "Configuração salva.")
            return True
        except (OSError, TypeError, ValueError) as exc:
            messagebox.showerror("Não foi possível salvar", str(exc))
            return False

    # ==================== RUNTIME ====================
    def _start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if not self._save_config(notify=False):
            self.notebook.select(self.target_tab)
            return
        try:
            config = load_config(self.config_path)
            CommandRegistry(config["commands"], config["input"]["default_press_seconds"])
            TargetResolver(config["target"]).validate()
        except (ConfigError, OSError, TypeError, ValueError) as exc:
            messagebox.showerror("Configuração incompleta", str(exc))
            return

        self.stop_event = threading.Event()
        self._set_status("Iniciando...", running=True)
        self._append_log("info", "Iniciando ChatPlays...")
        self.notebook.select(self.log_tab)
        self.worker = threading.Thread(
            target=self._run_worker,
            args=(config, self.stop_event),
            daemon=True,
            name="ChatPlaysRuntime",
        )
        self.worker.start()

    def _run_worker(self, config: dict[str, Any], stop_event: threading.Event) -> None:
        try:
            ChatPlaysApp(config, logger=self._log_wrapper).run(stop_event)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            self.log_queue.put(("error", f"ERRO: {exc}"))
        finally:
            self.log_queue.put(("info", "__CHATPLAYS_STOPPED__"))

    def _log_wrapper(self, message: str) -> None:
        # Parse log level from message prefix
        if message.startswith("[") and "]" in message:
            prefix = message[1:message.index("]")]
            if "input" in prefix.lower():
                self.log_queue.put(("warning", message))
            elif "twitch" in prefix.lower() or "youtube" in prefix.lower():
                self.log_queue.put(("info", message))
            elif "erro" in message.lower() or "error" in message.lower():
                self.log_queue.put(("error", message))
            else:
                self.log_queue.put(("info", message))
        else:
            self.log_queue.put(("info", message))

    def _stop(self) -> None:
        if self.stop_event:
            self.stop_event.set()
            self._set_status("Parando...", running=True)

    def _set_status(self, text: str, *, running: bool) -> None:
        self.status_var.set(f"Status: {text}")
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def _drain_log_queue(self) -> None:
        while True:
            try:
                level, line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if line == "__CHATPLAYS_STOPPED__":
                self._set_status("Parado", running=False)
            else:
                self._append_log(level, line)
        self.root.after(100, self._drain_log_queue)

    def _append_log(self, level: str, line: str) -> None:
        self.log_text.configure(state="normal")
        from datetime import datetime
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert("end", f"[{timestamp}] ", "timestamp")
        self.log_text.insert("end", f"{line}\n", level)
        if self.auto_scroll_var.get():
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.stop_event:
            self.stop_event.set()
        # Save window geometry
        self._window_geometry = self.root.geometry()
        self.root.destroy()

    def run(self) -> None:
        # Restore window geometry if saved
        try:
            self.root.geometry(self._window_geometry)
        except tk.TclError:
            pass
        self.root.mainloop()


def run_ui(config_path: Path) -> None:
    ChatPlaysUI(config_path).run()