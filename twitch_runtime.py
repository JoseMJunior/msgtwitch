"""Serviços compartilhados pelo terminal e pela janela; rede fora da thread da UI."""

import math
import os
import queue
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

import twitch_chat as chat
from twitch_storage import CredentialStore, DailyLog, ProjectLock, ROOT, SettingsStore


def failure_report(exc, stage=None):
    """Diagnóstico local sem corpos HTTP, variáveis locais ou texto de exceções inesperadas."""
    reference = uuid.uuid4().hex[:12]
    diagnostic = dict(reference=reference, exception_type=type(exc).__name__)
    if stage:
        diagnostic['stage'] = stage
    if isinstance(exc, chat.TwitchRequestError):
        for key in ('operation', 'endpoint', 'reason_code', 'status'):
            value = getattr(exc, key, None)
            if value is not None:
                diagnostic[key] = value
    diagnostic['frames'] = [
        f'{Path(frame.f_code.co_filename).name}:{line} ({frame.f_code.co_name})'
        for frame, line in traceback.walk_tb(exc.__traceback__)
    ][-12:]
    if isinstance(exc, (RuntimeError, ValueError)):
        message = str(exc)
    else:
        message = f'Falha interna ({type(exc).__name__}). Os envios foram interrompidos.'
    return chat.safe_terminal(f'{message} [Referência: {reference}]'), diagnostic


@dataclass(frozen=True)
class RunSettings:
    client_id: str
    channel: str
    message: str
    minimum: float = 60
    extra: float = 900
    count: int = 10
    pause: float = 3600

    def validated(self):
        if not isinstance(self.client_id, str) or not self.client_id.strip() or chat.has_control_characters(self.client_id):
            raise ValueError('Informe um Client ID válido.')
        chat.validate_message(self.message)
        chat.validate_interval(self.minimum)
        chat.validate_extra(self.extra, self.minimum)
        chat.validate_pause(self.pause)
        if type(self.count) is not int or self.count < 0:
            raise ValueError('A quantidade precisa ser um inteiro maior ou igual a zero.')
        return replace(self, client_id=self.client_id.strip(), channel=chat.parse_channel(self.channel))

    def as_config(self):
        return dict(client_id=self.client_id, channel=self.channel, message=self.message,
                    minimum_seconds=self.minimum, extra_seconds=self.extra, count=self.count,
                    pause_seconds=self.pause)


def parse_minutes(raw):
    try:
        value = float(raw.strip().replace(',', '.')) * 60
    except (ValueError, AttributeError, OverflowError):
        raise ValueError('Informe um tempo válido em minutos.') from None
    if not math.isfinite(value):
        raise ValueError('Informe um tempo finito em minutos.')
    return value


class PersistentSession(chat.TwitchSession):
    def __init__(self, client_id, store, log):
        super().__init__(client_id)
        self.store = store
        self.log = log

    def persist(self):
        if self.user_id:
            self.store.save(dict(client_id=self.client_id, access_token=self.token,
                                 refresh_token=self.refresh_token, user_id=self.user_id,
                                 expires_at=time.time() + max(0, self.expires_at - time.monotonic())))

    def restore(self):
        value = self.store.load(self.client_id)
        if value is None:
            return False
        self.token = chat.response_text(value, 'access_token')
        self.refresh_token = chat.response_text(value, 'refresh_token')
        self.user_id = chat.response_text(value, 'user_id')
        expiry = value.get('expires_at', 0)
        if type(expiry) not in {int, float} or not math.isfinite(expiry):
            raise RuntimeError('Prazo da autorização salva inválido. Autorize novamente.')
        self.expires_at = time.monotonic() + max(0, expiry - time.time())
        if expiry <= time.time() + 60:
            self.ensure_session()
        else:
            self.validate_token()
        self.log('connection', f'Autorização restaurada para {self.login}.')
        return True

    def accept_tokens(self, payload):
        self.token = chat.response_text(payload, 'access_token')
        self.refresh_token = chat.response_text(payload, 'refresh_token')
        self.expires_at = time.monotonic() + chat.response_seconds(payload, 'expires_in')
        # Uma renovação pode invalidar o refresh token anterior. Persistir antes
        # de outra chamada de rede permite recuperar após falha na validação.
        self.persist()
        self.validate_token()
        self.persist()
        self.log('connection', 'Autorização recebida ou renovada e salva com proteção do Windows.')

    def validate_token(self):
        try:
            return super().validate_token()
        except chat.TwitchError as exc:
            if exc.status == 401:
                self.store.delete()
            raise

    def ensure_session(self, *, force_refresh=False):
        try:
            return super().ensure_session(force_refresh=force_refresh)
        except chat.TwitchError as exc:
            if exc.status in {400, 401}:
                self.store.delete()
            raise

    def api(self, path, body=None):
        try:
            return super().api(path, body)
        except chat.TwitchError as exc:
            if exc.status == 401:
                self.store.delete()
            raise


class Controller:
    def __init__(self, directory=ROOT, *, session_factory=PersistentSession, now=None):
        self.directory = Path(directory)
        self.events = queue.Queue()
        self.commands = queue.Queue()
        self.stop_event = threading.Event()
        self.closing = threading.Event()
        self.thread = None
        self.session = None
        self.active = None
        self.state = 'Parado'
        self.session_factory = session_factory
        self.config = SettingsStore(self.directory / 'config.json')
        self.credentials = CredentialStore(self.directory / 'twitch-auth.dat')
        options = dict(on_event=lambda record: self.events.put(('log', record)),
                       on_day=lambda day: self.events.put(('day', day)))
        if now is not None:
            options['now'] = now
        self.log = DailyLog(self.directory, **options)
        self.log_failed = False

    def launch(self):
        self.thread = threading.Thread(target=self._worker, name='twitch-worker', daemon=False)
        self.thread.start()

    def submit(self, kind, value=None):
        if kind in {'start', 'connect'}:
            self.stop_event.clear()
        self.commands.put((kind, value))

    def stop(self):
        self.stop_event.set()

    def close(self):
        self.closing.set()
        self.stop_event.set()

    def _status(self, state, deadline=None):
        self.state = state
        self.events.put(('state', dict(state=state, deadline=deadline)))

    def _record(self, kind, description, **data):
        if kind == 'state':
            self._status(description, data.get('deadline'))
            return
        if kind == 'sent' and self.active is not None:
            data.update(channel=self.active.channel, account=self.session.login)
        try:
            self.log.record(kind, description, **data)
        except RuntimeError:
            self.log_failed = True
            raise

    def _tick(self):
        self.log.rollover()
        # Somente Apply é aceito durante uma execução; dados imutáveis são
        # trocados juntos na mesma thread que faz o próximo sorteio/envio.
        while True:
            try:
                kind, value = self.commands.get_nowait()
            except queue.Empty:
                break
            if kind == 'apply' and self.active is not None:
                try:
                    value = value.validated()
                    if (value.client_id, value.channel, value.count) != (
                            self.active.client_id, self.active.channel, self.active.count):
                        raise ValueError('Pare os envios antes de alterar canal, Client ID ou quantidade.')
                    self.config.save(value.as_config())
                    self._record('settings', 'Mensagem e tempos atualizados; esperas em andamento são mantidas.',
                                 message=value.message, minimum_seconds=value.minimum, extra_seconds=value.extra,
                                 pause_seconds=value.pause)
                    self.active = value
                    self.events.put(('applied', None))
                except ValueError as exc:
                    self.events.put(('notice', str(exc)))
        if self.closing.is_set() or self.stop_event.is_set():
            raise chat.Cancelled('Operação interrompida.')

    def _connect(self, client_id, force=False):
        if not isinstance(client_id, str) or not client_id.strip() or chat.has_control_characters(client_id):
            raise ValueError('Informe um Client ID válido.')
        client_id = client_id.strip()
        self._status('Autorizando')
        if self.session and self.session.client_id == client_id and self.session.token and not force:
            self.session.ensure_session()
            return self.session
        self.session = self.session_factory(client_id, self.credentials, self._record)
        if force or not self.session.restore():
            self.session.login_browser(
                on_code=lambda uri, code: self.events.put(('authorization', (uri, code))),
                stop_event=self.stop_event, tick=self._tick)
        if self.closing.is_set() or self.stop_event.is_set():
            raise chat.Cancelled('Operação interrompida.')
        self.config.save({'client_id': client_id})
        self.events.put(('account', self.session.login))
        self.events.put(('authorization', None))
        self._record('connection', f'Conta conectada: {self.session.login}.')
        return self.session

    def _run(self, settings):
        self.active = settings.validated()
        self.config.save(self.active.as_config())
        session = self._connect(self.active.client_id)
        self._status('Verificando renovação')
        # Device Code também autoriza clientes confidenciais, mas a renovação
        # deles exige segredo. Detectar isso antes de agendar qualquer envio.
        session.ensure_session(force_refresh=True)
        self._tick()
        self._record('connection', 'Renovação da autorização verificada antes dos envios.')
        channel_id = session.channel_id(self.active.channel)
        self._record('start', 'Envios iniciados. Shared Chat pode distribuir mensagens a outros canais.',
                     channel=self.active.channel, account=session.login)
        if self.active.count == 0 or self.active.count > 100:
            self._record('warning', 'Execução contínua ou acima de 100 mensagens; sem parada automática por volume.')
        def current():
            value = self.active
            return value.message, value.minimum, value.extra
        chat.send_repeated(session, channel_id, self.active.message, self.active.minimum, self.active.count,
                           extra=self.active.extra, pause=self.active.pause, pause_settings=lambda: self.active.pause,
                           stop_event=self.stop_event, tick=self._tick,
                           settings=current, on_event=self._record)
        self._record('stop', 'Quantidade solicitada concluída.')

    def _failure(self, exc):
        message, diagnostic = failure_report(exc, self.state)
        self._status('Erro')
        self.events.put(('notice', message))
        if not self.log_failed:
            try:
                self._record('error', message, diagnostic=diagnostic)
            except (RuntimeError, OSError):
                self.log_failed = True
        if self.session and not self.session.token:
            self.events.put(('account', None))

    def _worker(self):
        try:
            self.log.rollover()
            for record in self.log.today_records()[-200:]:
                self.events.put(('log', record))
            self._record('application', 'Aplicativo aberto.')
            config = self.config.load()
            client_id = os.environ.get('TWITCH_CLIENT_ID', '').strip() or config.get('client_id', '')
            if client_id and not self.closing.is_set():
                try:
                    self._status('Autorizando')
                    self.session = self.session_factory(client_id, self.credentials, self._record)
                    if self.session.restore():
                        self.events.put(('account', self.session.login))
                    self._status('Parado')
                except Exception as exc:
                    self._failure(exc)
                finally:
                    self.events.put(('ready', None))
            else:
                self._status('Parado')
                self.events.put(('ready', None))
            while not self.closing.is_set():
                try:
                    self.log.rollover()
                    kind, value = self.commands.get(timeout=0.5)
                except queue.Empty:
                    if self.closing.is_set():
                        break
                    if self.session and self.session.token:
                        try:
                            self.session.ensure_session()
                        except Exception as exc:
                            self._failure(exc)
                    continue
                try:
                    if kind == 'connect':
                        self._connect(value, force=True)
                    elif kind == 'start':
                        self._run(value)
                    elif kind == 'apply':
                        continue
                    self._status('Parado')
                except chat.Cancelled:
                    self._record('stop', 'Operação interrompida pelo usuário.')
                    self._status('Parado')
                except Exception as exc:
                    self._failure(exc)
                finally:
                    self.active = None
                    self.events.put(('authorization', None))
                    self.events.put(('ready', None))
        except Exception as exc:
            self.log_failed = True
            self._failure(exc)
        finally:
            if not self.log_failed:
                try:
                    self._record('application', 'Aplicativo encerrado.')
                except Exception as exc:
                    self._failure(exc)
            self.events.put(('closed', None))


class CliServices:
    def __init__(self, directory=ROOT):
        self.directory = Path(directory)
        self.log = DailyLog(directory)
        self.session = None
        self.channel = None

    def connect(self, client_id):
        self.session = PersistentSession(client_id, CredentialStore(self.directory / 'twitch-auth.dat'), self.record)
        self.log.rollover()
        if not self.session.restore():
            self.session.login_browser(tick=self.log.rollover)
        return self.session

    def record(self, kind, description, **data):
        if kind == 'state':
            return
        if kind == 'sent':
            data.update(channel=self.channel, account=self.session.login)
        self.log.record(kind, description, **data)

    def run(self, session, channel, channel_id, message, interval, count):
        self.channel = channel
        session.ensure_session(force_refresh=True)
        self.record('connection', 'Renovação da autorização verificada antes dos envios.')
        self.record('start', 'Envios iniciados pelo terminal.', channel=channel)
        try:
            chat.send_repeated(session, channel_id, message, interval, count,
                               on_event=self.record, tick=self.log.rollover)
        except (KeyboardInterrupt, RuntimeError) as exc:
            self.record('stop', 'Envios interrompidos pelo terminal.')
            raise
        else:
            self.record('stop', 'Quantidade solicitada concluída.')


def run_cli():
    with ProjectLock(ROOT):
        services = CliServices(ROOT)
        try:
            chat.main(services=services)
        except (chat.Cancelled, EOFError):
            raise
        except Exception as exc:
            message, diagnostic = failure_report(exc, 'Terminal')
            try:
                services.record('error', message, diagnostic=diagnostic)
            except (RuntimeError, OSError):
                message += ' Não foi possível gravar o diagnóstico no diário.'
            raise RuntimeError(message) from None
