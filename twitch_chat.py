"""Envia mensagens pelo chat oficial da Twitch. Python 3.10+, sem dependências."""

import json
import math
import os
import random
import re
import socket
import ssl
import sys
import time
import unicodedata
import webbrowser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

AUTH = "https://id.twitch.tv/oauth2/"
API = "https://api.twitch.tv/helix/"
SCOPE = "user:write:chat"
CONFIG_PATH = Path(__file__).resolve().with_name("config.json")
MIN_INTERVAL = 40
RANDOM_WINDOW = 15 * 60
BATCH_SIZE = 3
BATCH_PAUSE = 60 * 60
MAX_WAIT_SLICE = 60
MAX_RESPONSE_BYTES = 65536
INVALID_RESPONSE = "Resposta inválida da Twitch. O programa parou."
DROP_REASONS = {
    "msg_duplicate": "mensagem repetida",
    "user_banned": "conta banida do canal",
    "user_warned": "há um aviso de moderação pendente",
    "user_timed_out": "conta em timeout",
    "emote_only_mode": "canal aceita somente emotes",
    "slow_mode": "intervalo menor que o modo lento do canal",
    "followers_only_mode": "chat restrito a seguidores",
    "subs_only_mode": "chat restrito a inscritos",
    "unique_mode": "mensagem não atende ao modo de mensagens únicas",
    "verified_account": "o canal exige uma conta verificada",
    "channel_settings": "mensagem incompatível com as regras do chat",
    "automod_held": "mensagem retida pelo AutoMod",
    "msg_rejected": "mensagem rejeitada",
    "msg_bad_characters": "caracteres recusados pela Twitch",
    "banned_email_alias": "e-mail da conta bloqueado no canal",
    "banned_phone_alias": "telefone da conta bloqueado no canal",
    "verified_phone_number": "o canal exige telefone verificado",
    "channel_suspended": "canal indisponível ou suspenso",
}


def has_control_characters(value):
    return any(unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in value)


def safe_terminal(value):
    return "".join(
        char if unicodedata.category(char) not in {"Cc", "Zl", "Zp"} else "?"
        for char in str(value)
    )


def response_object(payload):
    if not isinstance(payload, dict):
        raise RuntimeError(INVALID_RESPONSE)
    return payload


def response_text(payload, key):
    value = response_object(payload).get(key)
    if not isinstance(value, str) or not value.strip() or has_control_characters(value):
        raise RuntimeError(INVALID_RESPONSE)
    return value


def response_seconds(payload, key, default=None):
    value = response_object(payload).get(key, default)
    try:
        valid = type(value) in {int, float} and math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise RuntimeError(INVALID_RESPONSE)
    return value


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # HTTPError devolve a resposta ao chamador, que a fecha sem seguir Location.
        raise HTTPError(req.full_url, code, "Redirecionamento HTTP bloqueado.", headers, fp)


HTTP_CLIENT = build_opener(RejectRedirects())


def validate_api_url(url):
    try:
        parsed = urlsplit(url)
        allowed_path = {
            "id.twitch.tv": "/oauth2/",
            "api.twitch.tv": "/helix/",
        }.get(parsed.hostname)
        valid = (
            not has_control_characters(url)
            and not any(char.isspace() for char in url)
            and parsed.scheme == "https"
            and parsed.username is None and parsed.password is None
            and parsed.port in {None, 443}
            and allowed_path is not None
            and parsed.path.startswith(allowed_path)
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeError("Destino HTTP não autorizado. O programa parou.")


def read_response(response):
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise RuntimeError(INVALID_RESPONSE)
    try:
        return response_object(json.loads(data))
    except (ValueError, UnicodeError, RecursionError):
        raise RuntimeError(INVALID_RESPONSE) from None


def request_context(url, form=None):
    parsed = urlsplit(url)
    endpoint = parsed.hostname + parsed.path
    operations = {
        'id.twitch.tv/oauth2/device': 'solicitar código de autorização',
        'id.twitch.tv/oauth2/token': 'obter autorização',
        'id.twitch.tv/oauth2/validate': 'validar autorização',
        'api.twitch.tv/helix/users': 'localizar canal',
        'api.twitch.tv/helix/chat/messages': 'enviar mensagem',
    }
    operation = operations.get(endpoint, 'consultar a Twitch')
    if endpoint not in operations:
        endpoint = 'endpoint oficial da Twitch'
    if endpoint == 'id.twitch.tv/oauth2/token' and form:
        if form.get('grant_type') == 'refresh_token':
            operation = 'renovar autorização'
    return dict(operation=operation, endpoint=endpoint)


# Correspondências exatas: respostas desconhecidas nunca são copiadas para logs.
HTTP_REASONS = {
    'authorization_pending': ('authorization_pending', 'Autorização ainda pendente.'),
    'slow_down': ('slow_down', 'A Twitch pediu mais tempo entre consultas de autorização.'),
    'invalid refresh token': ('invalid_refresh_token', 'O token de renovação foi recusado. Use Conectar / trocar conta para autorizar novamente.'),
    'invalid access token': ('invalid_access_token', 'O token de acesso foi recusado. Use Conectar / trocar conta para autorizar novamente.'),
    'invalid oauth token': ('invalid_access_token', 'O token de acesso foi recusado. Use Conectar / trocar conta para autorizar novamente.'),
    'invalid client': ('invalid_client', 'Aplicativo OAuth inválido. Confira o Client ID e o tipo Público no console da Twitch.'),
    'invalid client id': ('invalid_client', 'Client ID inválido. Confira o aplicativo no console da Twitch.'),
    'invalid client secret': ('invalid_client_secret', 'Configuração OAuth recusada. Este programa requer um aplicativo do tipo Público.'),
    'missing client secret': ('missing_client_secret', 'A renovação exige Client Secret. Configure o aplicativo deste Client ID como Público em dev.twitch.tv/console/apps (ou crie outro Público), depois use Conectar / trocar conta.'),
    'invalid_grant': ('invalid_grant', 'Autorização recusada ou expirada. Use Conectar / trocar conta para autorizar novamente.'),
    'expired_token': ('expired_token', 'Código de autorização expirado. Use Conectar / trocar conta para gerar outro.'),
    'access_denied': ('access_denied', 'Autorização negada. Use Conectar / trocar conta se quiser tentar novamente.'),
    'invalid_scope': ('invalid_scope', 'Permissão OAuth inválida. Autorize novamente a escrita no chat.'),
    'invalid_request': ('invalid_request', 'Parâmetros da requisição OAuth recusados. Confira o aplicativo e autorize novamente.'),
    'the message field is required.': ('missing_message', 'A Twitch não recebeu a mensagem obrigatória.'),
    'the message field in the request\'s body is required.': ('missing_message', 'A Twitch não recebeu a mensagem obrigatória.'),
    'the message field may not contain an empty string.': ('empty_message', 'A Twitch recusou uma mensagem vazia.'),
    'cannot set for_source_only if user access token is used.': ('invalid_source_only', 'Parâmetro de Shared Chat incompatível com token de usuário.'),
}


class TwitchRequestError(RuntimeError):
    def __init__(self, message, *, operation=None, endpoint=None, reason_code='unknown'):
        self.operation = operation
        self.endpoint = endpoint
        self.reason_code = reason_code
        context = f' Operação: {operation}. Endpoint: {endpoint}.' if operation else ''
        super().__init__(safe_terminal(message + context))


class TwitchError(TwitchRequestError):
    def __init__(self, status, message, **context):
        self.status = status
        self.message = message
        super().__init__(f"Twitch HTTP {status}: {message}", **context)


def http_failure_reason(status, payload):
    if isinstance(payload, dict):
        for key in ('message', 'error_description', 'error'):
            value = payload.get(key)
            if isinstance(value, str):
                known = HTTP_REASONS.get(value.strip().lower())
                if known:
                    code, description = known
                    # Os dois códigos controlam o polling já existente.
                    return code, code if code in {'authorization_pending', 'slow_down'} else description
    hints = {
        400: 'Requisição recusada. Motivo remoto não reconhecido; conteúdo omitido por segurança. Confira os dados e a autorização.',
        401: 'Autorização recusada ou expirada. Use Conectar / trocar conta para autorizar novamente.',
        403: 'Sem permissão para esta operação. Confira as permissões e as restrições do canal.',
        429: 'Limite de requisições atingido. Aguarde antes de reiniciar e confira os intervalos.',
    }
    message = hints.get(status, 'A Twitch recusou a operação. Confira o status HTTP no diagnóstico.')
    if status >= 500:
        message = 'Falha temporária no serviço da Twitch. Aguarde antes de iniciar novamente.'
    return 'unrecognized_response', message


def request_json(url, *, headers=None, form=None, body=None):
    validate_api_url(url)
    context = request_context(url, form)
    headers = dict(headers or {})
    data = None
    if form is not None:
        data = urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        with HTTP_CLIENT.open(Request(url, data=data, headers=headers), timeout=20) as response:
            return read_response(response)
    except HTTPError as exc:
        with exc:
            if 300 <= exc.code < 400:
                raise TwitchRequestError("Redirecionamento HTTP bloqueado. O programa parou.",
                                         reason_code='redirect_blocked', **context) from None
            payload = None
            try:
                payload = read_response(exc)
            except (RuntimeError, OSError, HTTPException):
                pass
        code, message = http_failure_reason(exc.code, payload)
        raise TwitchError(exc.code, message, reason_code=code, **context) from None
    except RuntimeError as exc:
        if str(exc) == INVALID_RESPONSE:
            raise TwitchRequestError(INVALID_RESPONSE, reason_code='invalid_response', **context) from None
        raise
    except (URLError, TimeoutError, OSError, HTTPException) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        code, description = 'connection_error', 'Falha de conexão'
        if isinstance(reason, TimeoutError):
            code, description = 'timeout', 'Tempo limite da conexão excedido'
        elif isinstance(reason, ssl.SSLError):
            code, description = 'tls_error', 'Falha na conexão HTTPS ou na validação do certificado'
        elif isinstance(reason, socket.gaierror):
            code, description = 'dns_error', 'Não foi possível resolver o endereço da Twitch'
        elif isinstance(reason, HTTPException):
            code, description = 'incomplete_response', 'Resposta HTTP interrompida ou inválida'
        caution = ('Um envio com resposta perdida pode ter chegado ao chat; confira antes de reiniciar.'
                   if context['operation'] == 'enviar mensagem' else
                   'Confira a conexão e tente conectar novamente. Nenhum reenvio automático foi feito.')
        raise TwitchRequestError(f'{description}. Os envios foram interrompidos. {caution}',
                                 reason_code=code, **context) from None


def parse_channel(value):
    value = value.strip()
    if not value:
        raise ValueError("Informe o link da live ou o nome do canal.")
    if "/" in value or ":" in value:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {
            "twitch.tv", "www.twitch.tv", "m.twitch.tv"
        }:
            raise ValueError("Use um link de canal da Twitch, como https://www.twitch.tv/tealzlol.")
        parts = parsed.path.strip("/").split("/")
        if len(parts) != 1:
            raise ValueError("Use o link do canal, sem /videos, /clip ou outras páginas.")
        value = parts[0]
    value = value.removeprefix("#").removeprefix("@").lower()
    if not re.fullmatch(r"[a-z0-9_]{1,25}", value):
        raise ValueError("Nome de canal inválido.")
    return value


def validate_message(message):
    if not isinstance(message, str) or not message.strip() or len(message) > 500:
        raise ValueError("A mensagem precisa ter entre 1 e 500 caracteres, em uma linha.")
    if has_control_characters(message):
        raise ValueError("A mensagem não pode conter quebras de linha ou caracteres de controle.")
    return message


def validate_activation_uri(value):
    try:
        parsed = urlsplit(value)
        valid = (
            isinstance(value, str) and not has_control_characters(value)
            and not any(char.isspace() for char in value)
            and parsed.scheme == "https"
            and parsed.hostname in {"twitch.tv", "www.twitch.tv"}
            and parsed.path == "/activate"
            and parsed.username is None and parsed.password is None
            and parsed.port in {None, 443}
        )
    except (TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise RuntimeError("Endereço de ativação inválido. O programa parou.")
    return value


class Cancelled(RuntimeError):
    pass


def wait_until(deadline, session=None, *, stop_event=None, tick=None):
    while True:
        if stop_event is not None and stop_event.is_set():
            raise Cancelled('Operação interrompida.')
        if tick is not None:
            tick()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if stop_event is None:
            time.sleep(min(MAX_WAIT_SLICE, remaining))
        elif stop_event.wait(min(1, remaining)):
            raise Cancelled('Operação interrompida.')
        if session is not None:
            session.ensure_session()


class TwitchSession:
    def __init__(self, client_id):
        self.client_id = client_id
        self.token = None
        self.refresh_token = None
        self.expires_at = 0
        self.validate_at = 0
        self.user_id = None
        self.login = None

    def accept_tokens(self, payload):
        try:
            token = response_text(payload, "access_token")
            refresh_token = response_text(payload, "refresh_token")
            expires_in = response_seconds(payload, "expires_in")
            self.token = token
            self.refresh_token = refresh_token
            self.expires_at = time.monotonic() + expires_in
            self.validate_token()
        except RuntimeError:
            self.clear()
            raise

    def clear(self):
        self.token = self.refresh_token = self.user_id = self.login = None
        self.expires_at = self.validate_at = 0

    def validate_token(self):
        try:
            if not self.token:
                raise RuntimeError("Sessão não autorizada. Execute o programa novamente.")
            info = response_object(request_json(AUTH + "validate", headers={"Authorization": "OAuth " + self.token}))
            scopes = info.get("scopes")
            if (info.get("client_id") != self.client_id or not isinstance(scopes, list)
                    or SCOPE not in scopes):
                raise RuntimeError("Autorização inválida: é necessária a permissão user:write:chat.")
            user_id = response_text(info, "user_id")
            if self.user_id is not None and self.user_id != user_id:
                raise RuntimeError("A conta autorizada não corresponde à sessão.")
            login = response_text(info, "login")
            if not re.fullmatch(r"[a-zA-Z0-9_]{1,25}", login):
                raise RuntimeError(INVALID_RESPONSE)
            expires_in = response_seconds(info, "expires_in")
            self.user_id = user_id
            self.login = safe_terminal(login)
            self.expires_at = time.monotonic() + expires_in
            self.validate_at = time.monotonic() + 3500
        except RuntimeError:
            self.clear()
            raise

    def login_browser(self, *, on_code=None, stop_event=None, tick=None):
        device = request_json(AUTH + "device", form={"client_id": self.client_id, "scopes": SCOPE})
        verification_uri = validate_activation_uri(response_text(device, "verification_uri"))
        user_code = response_text(device, "user_code")
        device_code = response_text(device, "device_code")
        expires_in = response_seconds(device, "expires_in")
        interval = max(1, response_seconds(device, "interval", 5))
        deadline = time.monotonic() + expires_in
        if on_code is None:
            print("\nAutorize a conta que enviará as mensagens no navegador.")
            print(f"Endereço: {safe_terminal(verification_uri)}\nCódigo: {safe_terminal(user_code)}")
        else:
            on_code(verification_uri, user_code)
        try:
            webbrowser.open(verification_uri)
        except webbrowser.Error:
            pass
        while time.monotonic() < deadline:
            wait_until(min(deadline, time.monotonic() + interval), stop_event=stop_event, tick=tick)
            if time.monotonic() >= deadline:
                break
            try:
                tokens = request_json(AUTH + "token", form={
                    "client_id": self.client_id,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "scopes": SCOPE,
                })
            except TwitchError as exc:
                if exc.status == 400 and exc.message == "authorization_pending":
                    continue
                if exc.status in {400, 429} and exc.message == "slow_down":
                    interval += 5
                    continue
                raise
            self.accept_tokens(tokens)
            return
        raise RuntimeError("O código de autorização expirou. Execute o programa novamente.")

    def ensure_session(self, *, force_refresh=False):
        try:
            if not self.token or not self.refresh_token:
                raise RuntimeError("Sessão não autorizada. Execute o programa novamente.")
            if force_refresh or time.monotonic() >= self.expires_at - 60:
                tokens = request_json(AUTH + "token", form={
                    "client_id": self.client_id,
                    "refresh_token": self.refresh_token,
                    "grant_type": "refresh_token",
                })
                self.accept_tokens(tokens)
            elif time.monotonic() >= self.validate_at:
                self.validate_token()
        except RuntimeError:
            self.clear()
            raise

    def api(self, path, body=None):
        self.ensure_session()
        try:
            return request_json(API + path, headers={
                "Authorization": "Bearer " + self.token,
                "Client-Id": self.client_id,
            }, body=body)
        except RuntimeError:
            self.clear()
            raise

    def channel_id(self, channel):
        users = response_object(self.api("users?" + urlencode({"login": channel}))).get("data")
        if not isinstance(users, list):
            raise RuntimeError(INVALID_RESPONSE)
        if not users:
            raise ValueError(f"O canal {channel!r} não foi encontrado.")
        if len(users) != 1:
            raise RuntimeError(INVALID_RESPONSE)
        return response_text(users[0], "id")

    def send(self, channel_id, message):
        response = self.api("chat/messages", body={
            "broadcaster_id": channel_id, "sender_id": self.user_id, "message": message,
        })
        results = response_object(response).get("data")
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
            raise RuntimeError("A Twitch não confirmou o envio. O programa parou.")
        result = results[0]
        if result.get("is_sent") is not True:
            reason = result.get("drop_reason") or {}
            code = reason.get("code") if isinstance(reason, dict) else None
            code = code if isinstance(code, str) and code in DROP_REASONS else "sem código conhecido"
            raise RuntimeError(
                f"Mensagem recusada ({code}): "
                f"{DROP_REASONS.get(code, 'verifique as restrições do chat')}. O programa parou."
            )


def ask(label, validator, default=None):
    while True:
        suffix = f" [{default}]" if default is not None else ""
        raw = input(label + suffix + ": ")
        try:
            return validator(str(default) if not raw.strip() and default is not None else raw)
        except ValueError as exc:
            print(f"Valor inválido: {safe_terminal(exc)}")


def integer_at_least(minimum):
    def validate(raw):
        number = int(raw)
        if number < minimum:
            raise ValueError(f"informe um número inteiro maior ou igual a {minimum}.")
        return number
    return validate


def validate_interval(seconds):
    try:
        valid = type(seconds) in {int, float} and math.isfinite(seconds) and seconds >= MIN_INTERVAL
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"informe um intervalo finito de pelo menos {MIN_INTERVAL} segundos.")
    return seconds


def parse_interval_seconds(raw):
    seconds = float(raw.strip().replace(",", "."))
    validate_interval(seconds)
    return seconds


def draw_interval(minimum, maximum, previous_minute=None):
    """Sorteia na faixa restante, excluindo o minuto inteiro anterior, sem retentativas."""
    if previous_minute is None or minimum == maximum:
        return random.uniform(minimum, maximum)
    blocked_start = previous_minute * 60
    blocked_end = (previous_minute + 1) * 60
    ranges = []
    if minimum < blocked_start:
        ranges.append((minimum, min(maximum, math.nextafter(blocked_start, -math.inf))))
    if maximum >= blocked_end:
        ranges.append((max(minimum, blocked_end), maximum))
    if not ranges:
        raise ValueError('A faixa precisa oferecer outro minuto inteiro. Aumente o acréscimo.')
    if len(ranges) == 1:
        return random.uniform(*ranges[0])
    # Mapear uma única amostra sobre os trechos permitidos mantém a distribuição
    # proporcional à duração, inclusive quando os limites contêm frações de minuto.
    left, right = ranges
    left_width = left[1] - left[0]
    right_width = right[1] - right[0]
    if left_width + right_width == 0:
        return random.choice(ranges)[0]
    offset = random.uniform(0, left_width + right_width)
    if offset < left_width:
        return min(left[1], left[0] + offset)
    return min(right[1], right[0] + (offset - left_width))


def send_repeated(session, channel_id, message, interval, count, *, extra=RANDOM_WINDOW,
                  pause=BATCH_PAUSE, pause_settings=None,
                  stop_event=None, tick=None, settings=None, on_event=None):
    validate_message(message)
    validate_interval(interval)
    validate_extra(extra, interval)
    validate_pause(pause)
    if type(count) is not int or count < 0:
        raise ValueError("A quantidade precisa ser um inteiro maior ou igual a zero.")
    sent = 0
    previous_minute = None
    def event(kind, description, **data):
        if on_event is not None:
            on_event(kind, description, **data)

    def wait(seconds, state):
        deadline = time.monotonic() + seconds
        event('state', state, deadline=deadline)
        wait_until(deadline, session, stop_event=stop_event, tick=tick)

    while count == 0 or sent < count:
        if stop_event is not None and stop_event.is_set():
            raise Cancelled('Operação interrompida.')
        if tick is not None:
            tick()
        if sent and sent % BATCH_SIZE == 0:
            if pause_settings is not None:
                pause = validate_pause(pause_settings())
            if pause:
                description = ('Pausa de 1 hora após 3 envios.' if pause == 3600
                               else f'Pausa de {pause / 60:g} min após 3 envios.')
                print(description, flush=True)
                event('pause', description, seconds=pause)
                wait(pause, 'Em pausa')
        if settings is not None:
            message, interval, extra = settings()
        delay = draw_interval(interval, interval + extra, previous_minute)
        previous_minute = int(delay // 60)
        delay_text = f'{previous_minute} min {int(delay % 60):02d} s'
        print(f"Aguardando {delay_text} para o próximo envio.", flush=True)
        event('wait', f'Espera sorteada: {delay_text}.', seconds=delay)
        wait(delay, 'Aguardando')
        if stop_event is not None and stop_event.is_set():
            raise Cancelled('Operação interrompida.')
        if settings is not None:
            message, _, _ = settings()
        if sent == 100:
            print("Aviso: o próximo envio ultrapassará 100 mensagens nesta execução. Continuando.", flush=True)
            event('warning', 'O próximo envio ultrapassará 100 mensagens nesta execução.')
        event('state', 'Enviando', deadline=None)
        session.send(channel_id, message)
        sent += 1
        event('sent', f'Mensagem enviada ({sent}).', message=message, number=sent)
        print(f"[{time.strftime('%H:%M:%S')}] Mensagem enviada ({sent}).", flush=True)
    return sent


def validate_extra(extra, interval):
    try:
        valid = (type(extra) in {int, float} and math.isfinite(extra) and extra >= 0
                 and math.isfinite(interval + extra))
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError('O acréscimo precisa ser finito, maior ou igual a zero e produzir um máximo finito.')
    if interval < interval + extra and int(interval // 60) == int((interval + extra) // 60):
        raise ValueError('A faixa aleatória precisa incluir pelo menos dois minutos inteiros diferentes. Aumente o acréscimo.')
    return extra


def validate_pause(seconds):
    try:
        valid = type(seconds) in {int, float} and math.isfinite(seconds) and seconds >= 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError('A pausa precisa ser um tempo finito maior ou igual a zero.')
    return seconds


def load_client_id():
    client_id = os.environ.get("TWITCH_CLIENT_ID", "").strip()
    if client_id:
        return client_id
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        client_id = config.get("client_id", "") if isinstance(config, dict) else ""
        return client_id.strip() if isinstance(client_id, str) else ""
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        print("Não foi possível ler config.json. Informe o Client ID novamente.")
        return ""


def save_client_id(client_id):
    try:
        from twitch_storage import SettingsStore
        SettingsStore(CONFIG_PATH).save({'client_id': client_id})
    except (OSError, RuntimeError):
        print("Não foi possível salvar o Client ID. Você poderá continuar nesta execução.")
    else:
        print("Client ID salvo em config.json para as próximas execuções.")


def main(services=None):
    print("Twitch — envio programado de mensagens\n")
    channel = ask("Link da live ou nome do canal", parse_channel)
    message = ask("Mensagem", validate_message)
    interval = ask("Intervalo mínimo em segundos (mínimo 40; 600 = 10 min; aceita decimais, como 40,5)", parse_interval_seconds, 60)
    count = ask("Quantidade de envios (0 = até você parar)", integer_at_least(0), 10)
    client_id = load_client_id()
    should_save_client_id = not client_id
    if not client_id:
        print("\nCopie o Client ID de um aplicativo Público criado em https://dev.twitch.tv/console/apps")
        client_id = ask("Client ID", lambda value: value.strip() or missing_client_id())
    if services is None:
        session = TwitchSession(client_id)
        session.login_browser()
    else:
        session = services.connect(client_id)
    if should_save_client_id:
        save_client_id(client_id)
    channel_id = session.channel_id(channel)
    print(f"\nConta: {safe_terminal(session.login)}\nCanal: https://www.twitch.tv/{channel}")
    print(f"Mensagem: {message}\nIntervalo aleatório: {interval:g} a {interval + RANDOM_WINDOW:g} s "
          f"({interval / 60:g} a {(interval + RANDOM_WINDOW) / 60:g} min) | Envios: {count or 'sem limite'}")
    print("O primeiro envio também aguarda um intervalo sorteado.")
    print("Após cada 3 envios: pausa de 1 hora e, depois, um novo intervalo sorteado.")
    print("Aviso Shared Chat: a Twitch pode distribuir a mensagem a todos os canais da sessão compartilhada.")
    if count == 0 or count > 100:
        print("Aviso: esta execução poderá ultrapassar 100 mensagens. Não haverá parada automática por volume.")
    if input("Confirmar o início dos envios? [s/N]: ").strip().lower() != "s":
        print("Envios cancelados. Nenhuma mensagem foi enviada.")
        return
    print("Agendamento iniciado. Para interromper, pressione Ctrl+C.\n")
    if services is None:
        send_repeated(session, channel_id, message, interval, count)
    else:
        services.run(session, channel, channel_id, message, interval, count)
    print("Envios concluídos.")


def missing_client_id():
    raise ValueError("informe o Client ID do aplicativo.")


if __name__ == "__main__":
    try:
        # Importar o nome canônico evita duas classes TwitchError ao executar como script.
        from twitch_runtime import run_cli
        run_cli()
    except (KeyboardInterrupt, EOFError):
        print("\nPrograma interrompido.")
    except (RuntimeError, ValueError, KeyError) as exc:
        print(f"\nErro: {safe_terminal(exc)}", file=sys.stderr)
        sys.exit(1)
