"""Janela Dracula. Execute: py -3.13 twitch_gui.py (ou python twitch_gui.py)."""

import ctypes
import math
import os
import queue
import time
import tkinter as tk
from tkinter import font, ttk

import twitch_chat as chat
from twitch_runtime import Controller, RunSettings, parse_minutes
from twitch_storage import ProjectLock, ROOT, SettingsStore

COLORS = dict(bg='#282A36', field='#44475A', fg='#F8F8F2', purple='#BD93F9',
              green='#50FA7B', yellow='#F1FA8C', red='#FF5555', cyan='#8BE9FD', muted='#B6B9CD')


def load_fonts():
    loaded = []
    if os.name == 'nt':
        gdi = ctypes.WinDLL('gdi32')
        gdi.AddFontResourceExW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        gdi.AddFontResourceExW.restype = ctypes.c_int
        for path in sorted((ROOT / 'assets' / 'fonts').glob('Roboto-*.ttf')):
            if gdi.AddFontResourceExW(str(path), 0x10, None):
                loaded.append(str(path))
    return loaded


def release_fonts(paths):
    if os.name == 'nt':
        gdi = ctypes.WinDLL('gdi32')
        gdi.RemoveFontResourceExW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        for path in paths:
            gdi.RemoveFontResourceExW(path, 0x10, None)


def enable_dpi():
    if os.name == 'nt':
        try:
            user = ctypes.WinDLL('user32')
            user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass


class TwitchWindow:
    def __init__(self, root, controller):
        self.root = root
        self.controller = controller
        self.busy = True
        self.running = False
        self.closing = False
        self.deadline = None
        self.state = 'Parado'
        self._log_dirty = False
        self.client_id_visible = False
        self.scale = float(root.tk.call('tk', 'scaling')) / (96 / 72)
        self.family = 'Roboto' if 'Roboto' in font.families(root) else 'Segoe UI'
        self._theme()
        self.root.title('Twitch • Mensagens programadas')
        self.root.configure(bg=COLORS['bg'])
        width = min(self.px(1100), root.winfo_screenwidth() - self.px(48))
        height = min(self.px(760), root.winfo_screenheight() - self.px(80))
        self.root.geometry(f'{width}x{height}')
        self.root.minsize(min(self.px(800), width), min(self.px(640), height))
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.variables = {key: tk.StringVar(root, value=value) for key, value in {
            'client_id': '', 'channel': '', 'message': '', 'minimum': '1', 'extra': '15',
            'pause': '60', 'count': '10'}.items()}
        self.account = tk.StringVar(root, 'Conta não conectada')
        self.status = tk.StringVar(root, 'Preparando…')
        self.remaining = tk.StringVar(root, 'Nenhum envio agendado')
        self.range_text = tk.StringVar(root)
        self.notice = tk.StringVar(root)
        self.authorization = tk.StringVar(root)
        self._build()
        self._load_settings()
        for key in ['minimum', 'extra']:
            self.variables[key].trace_add('write', self._range)
        self._range()
        self._set_busy(True)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(100, self._poll)

    def px(self, value):
        return max(1, round(value * self.scale))

    def _theme(self):
        for name in ['TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkFixedFont']:
            font.nametofont(name, root=self.root).configure(family=self.family, size=10)
        self.style = ttk.Style(self.root)
        self.style.theme_use('clam')
        self.style.configure('.', background=COLORS['bg'], foreground=COLORS['fg'],
                             font=(self.family, 10), bordercolor=COLORS['field'],
                             lightcolor=COLORS['field'], darkcolor=COLORS['field'])
        self.style.configure('Title.TLabel', font=(self.family, 18, 'bold'))
        self.style.configure('Section.TLabel', font=(self.family, 12, 'bold'))
        self.style.configure('Muted.TLabel', foreground=COLORS['muted'])
        self.style.configure('Purple.TLabel', foreground=COLORS['purple'])
        self.style.configure('Status.TLabel', foreground=COLORS['green'], font=(self.family, 11, 'bold'))
        self.style.configure('Notice.TLabel', foreground=COLORS['yellow'])
        self.style.configure('TEntry', fieldbackground=COLORS['field'], insertcolor=COLORS['fg'],
                             padding=self.px(4), selectbackground=COLORS['purple'], selectforeground=COLORS['bg'])
        self.style.map('TEntry', foreground=[('disabled', COLORS['muted'])],
                       fieldbackground=[('disabled', COLORS['bg'])],
                       bordercolor=[('focus', COLORS['purple'])])
        self.style.configure('TButton', padding=(self.px(10), self.px(6)), background=COLORS['field'],
                             foreground=COLORS['fg'], focuscolor=COLORS['purple'], borderwidth=1)
        self.style.configure('Small.TButton', padding=(self.px(5), 0), font=(self.family, 9))
        self.style.map('TButton', background=[('disabled', COLORS['bg']), ('active', '#55596F')],
                       foreground=[('disabled', COLORS['muted'])], bordercolor=[('focus', COLORS['purple'])])
        for name, color in [('Start', COLORS['purple']), ('Stop', COLORS['red'])]:
            self.style.configure(f'{name}.TButton', background=color, foreground=COLORS['bg'],
                                 font=(self.family, 10, 'bold'))
            self.style.map(f'{name}.TButton', background=[('disabled', COLORS['field']), ('active', COLORS['fg'])],
                           foreground=[('disabled', COLORS['muted']), ('active', COLORS['bg'])])
        self.style.configure('Vertical.TScrollbar', background=COLORS['field'], troughcolor=COLORS['bg'],
                             arrowcolor=COLORS['fg'], borderwidth=0)

    def _build(self):
        header = ttk.Frame(self.root, padding=(self.px(24), self.px(10)))
        header.grid(row=0, column=0, sticky='ew')
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text='TWITCH / AUTOMATION', style='Purple.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(header, text='Mensagens programadas', style='Title.TLabel').grid(row=1, column=0, sticky='w', pady=(4, 0))
        ttk.Label(header, textvariable=self.account, style='Muted.TLabel').grid(row=2, column=0, sticky='w', pady=(6, 0))
        ttk.Label(header, textvariable=self.status, style='Status.TLabel').grid(row=1, column=1, sticky='e')
        ttk.Label(header, textvariable=self.remaining, style='Muted.TLabel').grid(row=2, column=1, sticky='e')

        self.content = ttk.Frame(self.root, padding=(self.px(24), 0, self.px(24), self.px(12)))
        self.content.grid(row=1, column=0, sticky='nsew')
        self.content.columnconfigure(0, weight=0, minsize=self.px(380))
        self.content.columnconfigure(1, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.controls = ttk.Frame(self.content, padding=self.px(12), relief='solid', borderwidth=1)
        self.controls.grid(row=0, column=0, sticky='new', padx=(0, self.px(16)))
        self.controls.columnconfigure(0, weight=1)
        ttk.Label(self.controls, text='Configurações', style='Section.TLabel').grid(row=0, column=0, sticky='w', pady=(0, self.px(8)))

        form = ttk.Frame(self.controls)
        form.grid(row=1, column=0, sticky='ew')
        self.form = form
        form.columnconfigure(0, weight=1)
        self.locked = []
        row = 0
        for key, label in [('client_id', 'Client ID do aplicativo'), ('channel', 'Canal de destino')]:
            heading = ttk.Frame(form)
            heading.grid(row=row, column=0, sticky='ew', pady=(0, self.px(3)))
            heading.columnconfigure(0, weight=1)
            ttk.Label(heading, text=label).grid(row=0, column=0, sticky='w')
            field = ttk.Frame(form)
            field.grid(row=row + 1, column=0, sticky='ew', pady=(0, self.px(6)))
            field.columnconfigure(0, weight=1)
            entry = ttk.Entry(field, textvariable=self.variables[key], width=20)
            entry.grid(row=0, column=0, sticky='ew')
            self.locked.append(entry)
            row += 2
            if key == 'client_id':
                self.client_id_entry = entry
                self.client_id_entry.configure(show='•')
                self.client_id_toggle = ttk.Button(heading, text='Mostrar', style='Small.TButton',
                                                  command=self._toggle_client_id)
                self.client_id_toggle.grid(row=0, column=1, sticky='e')
                self.connect_button = ttk.Button(field, text='Conectar / trocar', command=self.connect)
                self.connect_button.grid(row=0, column=1, sticky='ew', padx=(self.px(6), 0))
        ttk.Label(form, text='Mensagem (até 500 caracteres)').grid(row=row, column=0, sticky='w', pady=(0, self.px(3)))
        self.message = tk.Text(form, height=2, width=32, wrap='word', font=(self.family, 10), bg=COLORS['field'],
                               fg=COLORS['fg'], insertbackground=COLORS['fg'], relief='flat', borderwidth=0,
                               highlightthickness=1, highlightbackground=COLORS['field'],
                               highlightcolor=COLORS['purple'], padx=self.px(8), pady=self.px(4),
                               selectbackground=COLORS['purple'], selectforeground=COLORS['bg'], undo=True)
        self.message.grid(row=row + 1, column=0, sticky='ew')
        self.message.bind('<Tab>', lambda event: self._next_focus(event, False))
        self.message.bind('<Shift-Tab>', lambda event: self._next_focus(event, True))
        row += 2
        times = ttk.Frame(form)
        times.grid(row=row, column=0, sticky='ew', pady=(self.px(6), 0))
        for column in range(2):
            times.columnconfigure(column, weight=1, uniform='time')
        self.time_entries = {}
        for index, (key, label) in enumerate([
                ('minimum', 'Mínimo (min)'), ('extra', 'Acréscimo (min)'),
                ('pause', 'Pausa após 3 envios (min)'), ('count', 'Envios (0 = sem limite)')]):
            group, column = divmod(index, 2)
            padding = (0, self.px(8)) if column == 0 else (0, 0)
            ttk.Label(times, text=label).grid(row=group * 2, column=column, sticky='w', padx=padding)
            entry = ttk.Entry(times, textvariable=self.variables[key], width=14)
            entry.grid(row=group * 2 + 1, column=column, sticky='ew',
                       pady=(self.px(3), self.px(6)), padx=padding)
            self.time_entries[key] = entry
        self.count_entry = self.time_entries['count']
        self.locked.append(self.count_entry)
        ttk.Label(form, textvariable=self.range_text, style='Purple.TLabel', wraplength=self.px(340)).grid(row=row + 1, column=0, sticky='w')

        actions = ttk.Frame(self.controls)
        actions.grid(row=2, column=0, sticky='ew', pady=(self.px(8), 0))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.start_button = ttk.Button(actions, text='Começar', style='Start.TButton', command=self.start)
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, self.px(8)))
        self.stop_button = ttk.Button(actions, text='Parar', style='Stop.TButton', command=self.stop)
        self.stop_button.grid(row=0, column=1, sticky='ew')
        self.apply_button = ttk.Button(actions, text='Aplicar mensagem e tempos', command=self.apply)
        self.apply_button.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(self.px(6), 0))

        self.log_panel = ttk.Frame(self.content, padding=self.px(16), relief='solid', borderwidth=1)
        self.log_panel.grid(row=0, column=1, sticky='nsew')
        self.log_panel.columnconfigure(0, weight=1)
        self.log_panel.rowconfigure(4, weight=1)
        ttk.Label(self.log_panel, text='Log de atividades', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(self.log_panel, text='Registros diários na pasta do projeto', style='Muted.TLabel').grid(row=1, column=0, sticky='w', pady=(6, self.px(10)))
        self.authorization_label = ttk.Label(self.log_panel, textvariable=self.authorization, style='Notice.TLabel', wraplength=self.px(320))
        self.authorization_label.grid(row=2, column=0, sticky='ew', pady=(0, self.px(10)))
        self.authorization_label.grid_remove()
        self.notice_label = ttk.Label(self.log_panel, textvariable=self.notice, style='Notice.TLabel', wraplength=self.px(320))
        self.notice_label.grid(row=3, column=0, sticky='ew', pady=(0, self.px(8)))
        self.notice_label.grid_remove()
        self.notice.trace_add('write', self._notice_changed)
        self.log_text = tk.Text(self.log_panel, wrap='word', state='disabled', font=(self.family, 10),
                                bg=COLORS['bg'], fg=COLORS['fg'], relief='flat', highlightthickness=0,
                                padx=self.px(4), pady=self.px(4), spacing3=self.px(8), width=35,
                                selectbackground=COLORS['purple'], selectforeground=COLORS['bg'])
        self.log_text.grid(row=4, column=0, sticky='nsew')
        log_scroll = ttk.Scrollbar(self.log_panel, orient='vertical', command=self.log_text.yview)
        log_scroll.grid(row=4, column=1, sticky='ns')
        self.log_text.configure(yscrollcommand=log_scroll.set)
        for tag, color in [('sent', 'green'), ('error', 'red'), ('warning', 'yellow'), ('pause', 'purple'), ('connection', 'cyan')]:
            self.log_text.tag_configure(tag, foreground=COLORS[color])
        ttk.Label(self.root, text='Shared Chat: a Twitch pode distribuir mensagens aos outros canais da sessão.',
                  style='Muted.TLabel', padding=(self.px(24), 0, self.px(24), self.px(8))).grid(row=2, column=0, sticky='w')

    def _notice_changed(self, *args):
        if self.notice.get():
            self.notice_label.grid()
        else:
            self.notice_label.grid_remove()

    def _next_focus(self, event, backwards):
        (event.widget.tk_focusPrev() if backwards else event.widget.tk_focusNext()).focus_set()
        return 'break'

    def _hide_client_id(self):
        self.client_id_visible = False
        self.client_id_entry.configure(show='•')
        self.client_id_toggle.configure(text='Mostrar')

    def _toggle_client_id(self):
        if self.busy or self.closing:
            return
        if self.client_id_visible:
            self._hide_client_id()
        else:
            self.client_id_visible = True
            self.client_id_entry.configure(show='')
            self.client_id_toggle.configure(text='Ocultar')

    def _load_settings(self):
        try:
            value = SettingsStore(self.controller.directory / 'config.json').load()
            for key in ['client_id', 'channel', 'message', 'count']:
                if key in value:
                    self.variables[key].set(str(value[key]))
            for key, config_key in [('minimum', 'minimum_seconds'), ('extra', 'extra_seconds'), ('pause', 'pause_seconds')]:
                if config_key in value and type(value[config_key]) in {int, float}:
                    self.variables[key].set(f'{value[config_key] / 60:g}')
            client_id = os.environ.get('TWITCH_CLIENT_ID', '').strip()
            if client_id:
                self.variables['client_id'].set(client_id)
            self.message.insert('1.0', self.variables['message'].get())
        except RuntimeError as exc:
            self.notice.set(str(exc))

    def _range(self, *args):
        try:
            minimum = parse_minutes(self.variables['minimum'].get())
            extra = parse_minutes(self.variables['extra'].get())
            chat.validate_interval(minimum)
            chat.validate_extra(extra, minimum)
            self.range_text.set(f'Espera sorteada: {minimum / 60:g} a {(minimum + extra) / 60:g} min')
        except ValueError:
            self.range_text.set('Revise o mínimo e o acréscimo.')

    def _settings(self):
        return RunSettings(self.variables['client_id'].get(), self.variables['channel'].get(),
                           self.message.get('1.0', 'end-1c'), parse_minutes(self.variables['minimum'].get()),
                           parse_minutes(self.variables['extra'].get()), int(self.variables['count'].get()),
                           pause=parse_minutes(self.variables['pause'].get())).validated()

    def _set_busy(self, busy):
        self.busy = busy
        if busy or self.closing:
            self._hide_client_id()
        for widget in self.locked + [self.start_button, self.connect_button, self.client_id_toggle]:
            widget.state(['disabled'] if busy or self.closing else ['!disabled'])
        self.stop_button.state(['!disabled'] if busy and not self.closing else ['disabled'])
        self.apply_button.state(['!disabled'] if self.running and not self.closing else ['disabled'])

    def connect(self):
        if self.busy:
            return
        self.notice.set('')
        self._set_busy(True)
        self.controller.submit('connect', self.variables['client_id'].get())

    def start(self):
        if self.busy:
            return
        try:
            settings = self._settings()
        except ValueError as exc:
            self.notice.set(str(exc))
            return
        self.notice.set('')
        self.running = True
        self._set_busy(True)
        self.controller.submit('start', settings)

    def stop(self):
        self.controller.stop()
        self.status.set('Parando…')
        self.apply_button.state(['disabled'])
        self.stop_button.state(['disabled'])

    def apply(self):
        try:
            settings = self._settings()
        except ValueError as exc:
            self.notice.set(str(exc))
            return
        self.notice.set('Aplicando alterações…')
        self.controller.submit('apply', settings)

    def _append_log(self, record):
        stamp = record['timestamp'].strftime('%d/%m/%Y %H:%M:%S %z')
        data = record['data']
        text = f"[{stamp}] {data['description']}\n"
        if record['event'] == 'sent':
            text += f"  {data.get('account', '')} → {data.get('channel', '')}: {data.get('message', '')}\n"
        elif record['event'] == 'error' and isinstance(data.get('diagnostic'), dict):
            diagnostic = data['diagnostic']
            text += f"  Etapa: {diagnostic.get('stage', 'não informada')} | Tipo: {diagnostic.get('exception_type', 'não informado')}\n"
            if diagnostic.get('reason_code'):
                text += f"  Motivo: {diagnostic['reason_code']}\n"
            for frame in diagnostic.get('frames', []):
                text += f"  Origem: {frame}\n"
        self.log_text.configure(state='normal')
        self.log_text.insert('end', text, record['event'])
        lines = int(self.log_text.index('end-1c').split('.')[0])
        if lines > 600:
            self.log_text.delete('1.0', f'{lines - 600 + 1}.0')
        self.log_text.configure(state='disabled')
        self._log_dirty = True

    def _poll(self):
        started = time.perf_counter()
        for _ in range(32):
            if time.perf_counter() - started >= 0.006:
                break
            try:
                kind, value = self.controller.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'log':
                self._append_log(value)
            elif kind == 'day':
                self.log_text.configure(state='normal')
                self.log_text.delete('1.0', 'end')
                self.log_text.configure(state='disabled')
            elif kind == 'state':
                self.state, self.deadline = value['state'], value['deadline']
                self.status.set(self.state)
                self.style.configure('Status.TLabel', foreground=COLORS['red'] if self.state == 'Erro' else COLORS['green'])
            elif kind == 'account':
                self.account.set(f'Conectado como {value}' if value else 'Conta não conectada')
            elif kind == 'notice':
                self.notice.set(value)
            elif kind == 'authorization':
                self.authorization.set(f'Autorize no navegador:\n{value[0]}\nCódigo: {value[1]}' if value else '')
                if value:
                    self.authorization_label.grid()
                else:
                    self.authorization_label.grid_remove()
            elif kind == 'applied':
                self.notice.set('Alterações aplicadas. Novos tempos valem nas próximas esperas.')
            elif kind == 'ready':
                self.running = False
                self._set_busy(False)
            elif kind == 'closed':
                self.running = False
                self._set_busy(True)
                self.stop_button.state(['disabled'])
                self.notice.set(self.notice.get() or 'Serviço encerrado. Reabra o aplicativo para continuar.')
        if self.deadline is not None:
            seconds = max(0, math.ceil(self.deadline - time.monotonic()))
            remaining = f'Tempo restante: {seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}'
        else:
            remaining = 'Nenhum envio agendado'
        if self.remaining.get() != remaining:
            self.remaining.set(remaining)
        if self._log_dirty:
            self.log_text.see('end')
            self._log_dirty = False
        if self.closing and (self.controller.thread is None or not self.controller.thread.is_alive()):
            self.root.destroy()
            return
        self.root.after(16 if not self.controller.events.empty() else 100, self._poll)

    def close(self):
        if self.closing:
            return
        self.closing = True
        self._set_busy(True)
        self.status.set('Encerrando…')
        self.notice.set('Aguardando eventual requisição em andamento e a gravação do diário.')
        self.controller.close()


def main():
    enable_dpi()
    paths = load_fonts()
    root = None
    try:
        with ProjectLock(ROOT):
            root = tk.Tk()
            controller = Controller(ROOT)
            TwitchWindow(root, controller)
            controller.launch()
            try:
                root.mainloop()
            finally:
                controller.close()
                if controller.thread is not None:
                    controller.thread.join()
    except (RuntimeError, OSError) as exc:
        if root is None:
            root = tk.Tk()
            root.withdraw()
        from tkinter import messagebox
        messagebox.showerror('Twitch — Não foi possível iniciar', chat.safe_terminal(exc), parent=root)
        root.destroy()
    finally:
        release_fonts(paths)


if __name__ == '__main__':
    main()
