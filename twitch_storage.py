"""Configuração, autorização protegida e diário local. Sem dependências externas."""

import ctypes
import json
import math
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def atomic_write(path, data):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class SettingsStore:
    def __init__(self, path=ROOT / 'config.json'):
        self.path = Path(path)

    def load(self):
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise RuntimeError('Não foi possível ler config.json. Corrija o arquivo antes de continuar.') from None
        if not isinstance(value, dict):
            raise RuntimeError('config.json precisa conter um objeto JSON.')
        return value

    def save(self, updates):
        value = self.load()
        value.update(updates)
        try:
            atomic_write(self.path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        except OSError:
            raise RuntimeError('Não foi possível salvar as configurações.') from None


def _dpapi(data, decrypt=False):
    if os.name != 'nt':
        raise RuntimeError('A autorização persistente requer o Windows (DPAPI).')
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise RuntimeError('Não foi possível acessar a autorização protegida deste usuário do Windows.')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


class CredentialStore:
    def __init__(self, path=ROOT / 'twitch-auth.dat', protect=None, unprotect=None):
        self.path = Path(path)
        self.protect = protect or _dpapi
        self.unprotect = unprotect or (lambda data: _dpapi(data, decrypt=True))

    def load(self, client_id):
        try:
            encrypted = self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            raise RuntimeError('Não foi possível ler a autorização salva.') from None
        try:
            value = json.loads(self.unprotect(encrypted).decode('utf-8'))
            if not isinstance(value, dict):
                raise ValueError
            if value.get('client_id') != client_id:
                return None
            for key in ['access_token', 'refresh_token', 'user_id']:
                if not isinstance(value.get(key), str) or not value[key].strip():
                    raise ValueError
            return value
        except (ValueError, UnicodeError, RuntimeError, OSError):
            raise RuntimeError('Autorização salva indisponível. Use Conectar para autorizar novamente.') from None

    def save(self, value):
        try:
            encrypted = self.protect(json.dumps(value).encode('utf-8'))
            atomic_write(self.path, encrypted)
        except (OSError, RuntimeError):
            raise RuntimeError('Não foi possível salvar a autorização protegida. Os envios foram interrompidos.') from None

    def delete(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise RuntimeError('Não foi possível remover a autorização inválida.') from None


class ProjectLock:
    """Bloqueio do SO: também é liberado se o processo terminar inesperadamente."""
    def __init__(self, directory=ROOT):
        self.path = Path(directory) / '.twitch-instance.lock'
        self.stream = None

    def __enter__(self):
        self.stream = self.path.open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                if self.path.stat().st_size == 0:
                    self.stream.write(b'0')
                    self.stream.flush()
                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            self.stream = None
            raise RuntimeError('Já existe uma instância do bot usando esta pasta.') from None
        return self

    def __exit__(self, *args):
        if self.stream is not None:
            self.stream.close()
            self.stream = None


def local_now():
    return datetime.now().astimezone()


def local_day_hours(day):
    start = time.mktime(day.timetuple())
    end = time.mktime((day + timedelta(days=1)).timetuple())
    return (end - start) / 3600


class DailyLog:
    def __init__(self, directory=ROOT, now=local_now, on_event=None, day_hours=local_day_hours, on_day=None):
        self.directory = Path(directory)
        self.now = now
        self.on_event = on_event or (lambda record: None)
        self.day_hours = day_hours
        self.on_day = on_day or (lambda day: None)
        self.current_day = None
        self.warned = set()

    @staticmethod
    def header(day):
        return f'# Twitch — {day.isoformat()}\n\n'

    def path(self, day):
        return self.directory / f'twitch-log-{day.isoformat()}.md'

    def read(self, path, day):
        text = path.read_text(encoding='utf-8')
        header = self.header(day)
        if not text.startswith(header):
            raise ValueError('Cabeçalho inválido')
        body = text[len(header):]
        if re.fullmatch(r'- Total de mensagens confirmadas: \d+\n'
                        r'- Frequência média: \d+\.\d{4} mensagens/h\n'
                        r'- Tempo médio entre mensagens: (?:\d+\.\d{2} s|não disponível)\n', body):
            return None
        records = []
        for line in body.splitlines():
            if not line.startswith('- '):
                raise ValueError('Registro inválido')
            timestamp, event, raw = line[2:].split(' | ', 2)
            stamp = datetime.fromisoformat(timestamp)
            data = json.loads(raw)
            if (stamp.tzinfo is None or stamp.date() != day or not isinstance(data, dict)
                    or not isinstance(data.get('description'), str)
                    or not re.fullmatch('[a-z_]+', event)):
                raise ValueError('Registro inválido')
            records.append(dict(timestamp=stamp, event=event, data=data))
        return records

    def rollover(self):
        today = self.now().date()
        if today == self.current_day:
            return
        warnings = []
        for path in sorted(self.directory.glob('twitch-log-????-??-??.md')):
            try:
                day = date.fromisoformat(path.stem.removeprefix('twitch-log-'))
                if day >= today:
                    continue
                records = self.read(path, day)
                if records is None:
                    continue
                stamps = sorted(record['timestamp'].timestamp() for record in records
                                if record['event'] == 'sent')
                total = len(stamps)
                hours = self.day_hours(day)
                if not math.isfinite(hours) or hours <= 0:
                    raise ValueError('Duração do dia inválida')
                average = f'{(stamps[-1] - stamps[0]) / (total - 1):.2f} s' if total > 1 else 'não disponível'
                summary = (self.header(day) + f'- Total de mensagens confirmadas: {total}\n'
                           f'- Frequência média: {total / hours:.4f} mensagens/h\n'
                           f'- Tempo médio entre mensagens: {average}\n')
                atomic_write(path, summary.encode('utf-8'))
            except (ValueError, UnicodeError, KeyError, TypeError, OverflowError):
                if path.name not in self.warned:
                    warnings.append(f'Arquivo inválido preservado: {path.name}')
                    self.warned.add(path.name)
            except OSError:
                raise RuntimeError('Falha ao consolidar o diário. Novos envios foram interrompidos.') from None
        path = self.path(today)
        try:
            if path.exists():
                if self.read(path, today) is None:
                    raise ValueError('Dia já consolidado; confira o relógio do Windows')
            else:
                atomic_write(path, self.header(today).encode('utf-8'))
        except (OSError, ValueError, UnicodeError, TypeError):
            raise RuntimeError('Não foi possível abrir o diário de hoje. Confira o arquivo e o relógio do Windows.') from None
        self.current_day = today
        self.on_day(today)
        for warning in warnings:
            self.record('warning', warning)

    def record(self, event, description, **data):
        self.rollover()
        stamp = self.now()
        if stamp.date() != self.current_day:
            self.rollover()
            stamp = self.now()
        if not re.fullmatch('[a-z_]+', event):
            raise ValueError('Tipo de evento inválido')
        data = dict(data, description=description)
        line = f'- {stamp.isoformat(timespec="microseconds")} | {event} | {json.dumps(data, ensure_ascii=False)}\n'
        record = dict(timestamp=stamp, event=event, data=data)
        try:
            with self.path(stamp.date()).open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError:
            self.on_event(record)
            raise RuntimeError('Falha ao gravar o diário. Novos envios foram interrompidos.') from None
        self.on_event(record)
        return record

    def today_records(self):
        self.rollover()
        return self.read(self.path(self.current_day), self.current_day) or []
