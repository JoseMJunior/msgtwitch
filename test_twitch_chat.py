import io
import json
import os
import socket
import ssl
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, build_opener
from urllib.response import addinfourl

import twitch_chat as chat


class FakeClock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        if not 0 < seconds <= 60:
            raise AssertionError('Espera sem limite de 60 segundos')
        self.sleeps.append(seconds)
        self.now += seconds


def token_info(**changes):
    info = {'client_id': 'client', 'scopes': [chat.SCOPE], 'user_id': 'sender',
            'login': 'me', 'expires_in': 100000}
    info.update(changes)
    return info


def authorized_session():
    session = chat.TwitchSession('client')
    session.token = 'SYNTHETIC_ACCESS_TOKEN'
    session.refresh_token = 'SYNTHETIC_REFRESH_TOKEN'
    session.user_id = 'sender'
    session.login = 'me'
    session.expires_at = 100000
    session.validate_at = 3500
    return session


def device_info(**changes):
    info = {'verification_uri': 'https://www.twitch.tv/activate?public=true&device-code=CODE',
            'user_code': 'CODE', 'device_code': 'SYNTHETIC_DEVICE_CODE',
            'expires_in': 100, 'interval': 5}
    info.update(changes)
    return info


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.output = io.StringIO()
        self.errors = io.StringIO()
        for context in [redirect_stdout(self.output), redirect_stderr(self.errors),
                        patch('twitch_chat.time.monotonic', self.clock.monotonic),
                        patch('twitch_chat.time.sleep', self.clock.sleep),
                        patch('socket.socket', side_effect=AssertionError('Rede real proibida nos testes'))]:
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        browser_patch = patch('twitch_chat.webbrowser.open')
        self.browser = browser_patch.start()
        self.addCleanup(browser_patch.stop)
        self.random_delay = self.patched('twitch_chat.random.uniform', side_effect=lambda lower, upper: lower)

    def patched(self, *args, **kwargs):
        context = patch(*args, **kwargs)
        result = context.start()
        self.addCleanup(context.stop)
        return result


class InputTests(OfflineTests):
    def test_interval_seconds(self):
        for raw, seconds in [('40', 40), ('40,5', 40.5), ('60.5', 60.5), ('120', 120), ('1e290', 1e290)]:
            with self.subTest(raw=raw):
                self.assertEqual(chat.parse_interval_seconds(raw), seconds)
        for raw in ['39.999', '0', '-1', 'nan', 'inf', '-inf', '1e309', '', 'abc']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                chat.parse_interval_seconds(raw)

    def test_channel_links(self):
        for value in ['Tealzlol', 'https://www.twitch.tv/tealzlol?ref=test', 'twitch.tv/tealzlol/', '#tealzlol']:
            self.assertEqual(chat.parse_channel(value), 'tealzlol')
        for value in ['', 'https://evil.example/tealzlol', 'https://twitch.tv.evil.example/a', 'https://twitch.tv/videos/123', 'https://twitch.tv/']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                chat.parse_channel(value)

    def test_message_limits_and_controls(self):
        for message in ['Olá! 🎉', 'Família 👨\u200d👩\u200d👧', 'a' * 500]:
            self.assertEqual(chat.validate_message(message), message)
        for message in ['', '   ', 'a' * 501, None, 12]:
            with self.subTest(message=message), self.assertRaises(ValueError):
                chat.validate_message(message)
        for control in ['\n', '\r', '\t', '\x00', '\x1b', '\x7f', '\x85', '\u2028', '\u2029']:
            with self.subTest(control=repr(control)), self.assertRaises(ValueError):
                chat.validate_message('Olá' + control)

    def test_ask_does_not_strip_away_message_controls(self):
        with patch('builtins.input', side_effect=['Olá\t', 'Olá']):
            self.assertEqual(chat.ask('Mensagem', chat.validate_message), 'Olá')
        self.assertIn('caracteres de controle', self.output.getvalue())

    def test_external_terminal_controls_are_neutralized(self):
        self.assertEqual(chat.safe_terminal('Olá\x1b[2J\n\x85'), 'Olá?[2J??')
        self.assertNotIn('\x1b', str(chat.TwitchError(400, 'texto\x1b[2J')))


class SendingTests(OfflineTests):
    def test_count_and_interval(self):
        session = Mock()
        self.assertEqual(chat.send_repeated(session, '123', 'Olá', 40, 3), 3)
        self.assertEqual(session.send.call_count, 3)
        self.assertEqual(self.clock.sleeps, [40, 60, 40])
        self.assertEqual(session.ensure_session.call_count, 3)
        self.assertEqual(self.random_delay.call_count, 3)

    def test_interval_starts_after_send_completion_without_catch_up(self):
        session = Mock()
        starts = []

        def slow_send(*args):
            starts.append(self.clock.now)
            self.clock.now += 7

        session.send.side_effect = slow_send
        with patch('twitch_chat.draw_interval', side_effect=[40, 70, 50]):
            chat.send_repeated(session, '123', 'Olá', 40, 3)
        self.assertEqual(starts, [40, 117, 174])

    def test_single_send_waits_before_sending_and_never_after(self):
        self.assertEqual(chat.send_repeated(Mock(), '123', 'Olá', 40, 1), 1)
        self.assertEqual(self.clock.sleeps, [40])

    def test_random_intervals_and_repeated_hourly_pauses(self):
        session = Mock()
        starts = []
        session.send.side_effect = lambda *args: starts.append(self.clock.now)
        # Intervalo base de 10 min: sorteios incluem os limites de 10 e 25 min.
        with patch('twitch_chat.draw_interval', side_effect=[840, 1200, 600, 900, 600, 1500, 600]) as draw:
            self.assertEqual(chat.send_repeated(session, '123', 'Olá', 600, 7), 7)
        self.assertEqual(starts, [840, 2040, 2640, 7140, 7740, 9240, 13440])
        self.assertEqual(draw.call_count, 7)
        self.assertEqual([call.args[2] for call in draw.call_args_list], [None, 14, 20, 10, 15, 10, 25])
        for call in draw.call_args_list:
            self.assertEqual(call.args[:2], (600, 1500))
        self.assertEqual(self.output.getvalue().count('Pausa de 1 hora'), 2)

    def test_finished_batch_has_no_trailing_pause_or_random_draw(self):
        for count in [3, 6]:
            with self.subTest(count=count):
                self.clock.now = 0
                self.random_delay.reset_mock()
                chat.send_repeated(Mock(), '123', 'Olá', 40, count)
                total_wait = sum(40 if index % 2 == 0 else 60 for index in range(count))
                self.assertEqual(self.clock.now, total_wait + (count // 3 - 1) * 3600)
                self.assertEqual(self.random_delay.call_count, count)

    def test_failure_or_cancellation_during_pause_prevents_next_send(self):
        for failure in [RuntimeError('revogada'), KeyboardInterrupt()]:
            with self.subTest(failure=type(failure).__name__):
                session = Mock()
                self.random_delay.reset_mock()
                session.ensure_session.side_effect = [None, None, None, failure]
                with self.assertRaises(type(failure)):
                    chat.send_repeated(session, '123', 'Olá', 40, 0)
                self.assertEqual(session.send.call_count, 3)
                self.assertEqual(self.random_delay.call_count, 3)

    def test_cancellation_during_first_interval_never_sends(self):
        session = Mock()
        session.ensure_session.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            chat.send_repeated(session, '123', 'Olá', 40, 0)
        session.send.assert_not_called()

    def test_invalid_arguments_never_send(self):
        cases = [('Olá', 39, 1), ('Olá', float('nan'), 1), ('Olá', float('inf'), 1),
                 ('Olá', '40', 1), ('Olá', True, 1), ('Olá', 10 ** 1000, 1),
                 ('Olá', 40, -1), ('Olá', 40, 1.5), ('Olá', 40, True),
                 ('Olá', 40, '1'), ('', 40, 1), ('Olá\x1b', 40, 1)]
        for message, interval, count in cases:
            with self.subTest(interval=interval, count=count):
                session = Mock()
                with self.assertRaises(ValueError):
                    chat.send_repeated(session, '123', message, interval, count)
                session.send.assert_not_called()
        self.assertEqual(self.clock.sleeps, [])

    def test_count_100_has_no_threshold_warning(self):
        self.assertEqual(chat.send_repeated(Mock(), '123', 'Olá', 40, 100), 100)
        self.assertNotIn('próximo envio ultrapassará', self.output.getvalue())

    def test_count_101_warns_before_send_101_and_continues(self):
        session = Mock()

        def inspect_warning(*args):
            if session.send.call_count == 101:
                self.assertIn('próximo envio ultrapassará 100', self.output.getvalue())

        session.send.side_effect = inspect_warning
        self.assertEqual(chat.send_repeated(session, '123', 'Olá', 40, 101), 101)
        self.assertEqual(session.send.call_count, 101)
        self.assertEqual(self.output.getvalue().count('próximo envio ultrapassará'), 1)

    def test_continuous_mode_continues_after_100_until_cancelled(self):
        session = Mock()

        def cancel_after_105(*args):
            if session.send.call_count > 105:
                raise KeyboardInterrupt

        session.send.side_effect = cancel_after_105
        with self.assertRaises(KeyboardInterrupt):
            chat.send_repeated(session, '123', 'Olá', 40, 0)
        self.assertEqual(session.send.call_count, 106)
        self.assertEqual(self.output.getvalue().count('próximo envio ultrapassará'), 1)
        self.assertIn('Mensagem enviada (105)', self.output.getvalue())

    def test_rejection_429_network_failure_and_cancel_stop_without_retry(self):
        for failure in [RuntimeError('recusada'), chat.TwitchError(429, 'limite'), RuntimeError('conexão'), KeyboardInterrupt()]:
            with self.subTest(failure=type(failure).__name__):
                session = Mock()
                session.send.side_effect = [None, failure]
                with self.assertRaises(type(failure)):
                    chat.send_repeated(session, '123', 'Olá', 40, 0)
                self.assertEqual(session.send.call_count, 2)
                self.assertEqual(session.ensure_session.call_count, 2)

    def test_session_failure_during_wait_prevents_next_send(self):
        session = Mock()
        session.ensure_session.side_effect = RuntimeError('revogada')
        with self.assertRaises(RuntimeError):
            chat.send_repeated(session, '123', 'Olá', 7200, 2)
        session.send.assert_not_called()
        self.assertEqual(self.clock.sleeps, [60])

    def test_huge_finite_interval_uses_bounded_wait(self):
        session = Mock()
        session.ensure_session.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            chat.send_repeated(session, '123', 'Olá', 1e290, 2)
        self.assertEqual(self.clock.sleeps, [60])
        session.send.assert_not_called()

    def test_malformed_send_responses_stop(self):
        session = authorized_session()
        for payload in [None, [], {}, {'data': []}, {'data': [None]}, {'data': {}},
                        {'data': [{'is_sent': 'true'}]}, {'data': [{'is_sent': 1}]},
                        {'data': [{'is_sent': True}, {'is_sent': True}]},
                        {'data': [{'is_sent': False, 'drop_reason': ['bad']}]},
                        {'data': [{'is_sent': False, 'drop_reason': {'code': ['bad']}}]}]:
            with self.subTest(payload=payload), patch.object(session, 'api', return_value=payload):
                with self.assertRaises(RuntimeError):
                    session.send('123', 'Olá')

    def test_drop_reason_is_safe_and_not_reported_as_success(self):
        session = authorized_session()
        for code in ['user_timed_out', 'SYNTHETIC_ACCESS_TOKEN\x1b[2J']:
            with self.subTest(code=code):
                payload = {'data': [{'is_sent': False, 'drop_reason': {
                    'code': code, 'message': 'SYNTHETIC_REFRESH_TOKEN\x1b[2J'}}]}
                with patch.object(session, 'api', return_value=payload), self.assertRaises(RuntimeError) as caught:
                    session.send('123', 'Olá')
                text = str(caught.exception)
                self.assertNotIn('SYNTHETIC_', text)
                self.assertNotIn('\x1b', text)
                if code == 'user_timed_out':
                    self.assertIn(code, text)


class SessionTests(OfflineTests):
    def test_validation_rejects_wrong_client_account_and_scopes(self):
        for changes in [{'client_id': 'other'}, {'user_id': 'other'}, {'scopes': []}, {'scopes': chat.SCOPE}]:
            with self.subTest(changes=changes):
                session = authorized_session()
                with patch('twitch_chat.request_json', return_value=token_info(**changes)):
                    with self.assertRaises(RuntimeError):
                        session.validate_token()
                self.assertIsNone(session.token)
                self.assertIsNone(session.refresh_token)

    def test_malformed_token_validation_clears_session(self):
        for payload in [None, [], {}, token_info(login=[]), token_info(login='bad\x1b'),
                        token_info(login='not/a/login'), token_info(user_id=None),
                        token_info(expires_in=True), token_info(expires_in=float('nan')),
                        token_info(expires_in=10 ** 1000)]:
            with self.subTest(payload=payload):
                session = authorized_session()
                with patch('twitch_chat.request_json', return_value=payload), self.assertRaises(RuntimeError):
                    session.validate_token()
                self.assertIsNone(session.token)

    def test_malformed_token_payloads_clear_session(self):
        for payload in [None, [], {}, {'access_token': 'access', 'refresh_token': [], 'expires_in': 100},
                        {'access_token': 'access\r\n', 'refresh_token': 'refresh', 'expires_in': 100}]:
            session = authorized_session()
            with self.subTest(payload=payload), self.assertRaises(RuntimeError):
                session.accept_tokens(payload)
            self.assertIsNone(session.token)
            self.assertIsNone(session.refresh_token)

    def test_refresh_rotates_refresh_token_and_validates_it(self):
        session = authorized_session()
        session.expires_at = 50
        with patch('twitch_chat.request_json', side_effect=[
            {'access_token': 'new_access', 'refresh_token': 'new_refresh', 'expires_in': 3600},
            token_info(expires_in=3600),
        ]) as request:
            session.ensure_session()
        self.assertEqual(session.refresh_token, 'new_refresh')
        self.assertEqual(session.token, 'new_access')
        self.assertEqual(request.call_args_list[0].kwargs['form']['refresh_token'], 'SYNTHETIC_REFRESH_TOKEN')
        self.assertEqual(request.call_args_list[1].args[0], chat.AUTH + 'validate')

    def test_refresh_failure_clears_tokens_and_stops(self):
        session = authorized_session()
        session.expires_at = 50
        with patch('twitch_chat.request_json', side_effect=chat.TwitchError(401, 'revogada')) as request:
            with self.assertRaises(chat.TwitchError):
                session.ensure_session()
        request.assert_called_once()
        self.assertIsNone(session.token)
        self.assertIsNone(session.refresh_token)

    def test_force_refresh_checks_renewal_even_when_access_token_is_valid(self):
        session = authorized_session()
        with patch('twitch_chat.request_json', side_effect=[
            {'access_token': 'new_access', 'refresh_token': 'new_refresh', 'expires_in': 3600},
            token_info(expires_in=3600),
        ]) as request:
            session.ensure_session(force_refresh=True)
        self.assertEqual(request.call_count, 2)
        form = request.call_args_list[0].kwargs['form']
        self.assertEqual(form['grant_type'], 'refresh_token')
        self.assertNotIn('client_secret', form)
        self.assertEqual(session.token, 'new_access')
        self.assertEqual(session.refresh_token, 'new_refresh')

    def test_long_wait_validates_within_each_hour(self):
        session = authorized_session()
        validations = []
        sends = []

        def response(url, **kwargs):
            if url == chat.AUTH + 'validate':
                validations.append(self.clock.now)
                return token_info()
            sends.append(self.clock.now)
            return {'data': [{'is_sent': True}]}

        with patch('twitch_chat.request_json', side_effect=response):
            self.assertEqual(chat.send_repeated(session, '123', 'Olá', 7200, 2), 2)
        self.assertEqual(sends, [7200, 14460])
        self.assertEqual(len(validations), 4)
        times = [0] + validations + [14460]
        self.assertTrue(all(b - a <= 3600 for a, b in zip(times, times[1:])))
        self.assertTrue(all(seconds <= 60 for seconds in self.clock.sleeps))

    def test_revocation_during_long_wait_prevents_next_send(self):
        session = authorized_session()
        with patch('twitch_chat.request_json', side_effect=chat.TwitchError(401, 'revogada')) as request, \
                self.assertRaises(chat.TwitchError):
            chat.send_repeated(session, '123', 'Olá', 7200, 2)
        self.assertEqual(request.call_count, 1)
        self.assertLessEqual(self.clock.now, 3600)
        self.assertIsNone(session.token)

    def test_long_wait_refreshes_and_rotates_tokens_before_expiration(self):
        session = authorized_session()
        session.expires_at = 3600
        refreshes = []

        def response(url, **kwargs):
            if url == chat.AUTH + 'token':
                refreshes.append((self.clock.now, kwargs['form']['refresh_token']))
                return {'access_token': 'new_access', 'refresh_token': 'rotated_' + str(len(refreshes)), 'expires_in': 3600}
            if url == chat.AUTH + 'validate':
                return token_info(expires_in=3600)
            return {'data': [{'is_sent': True}]}

        with patch('twitch_chat.request_json', side_effect=response):
            self.assertEqual(chat.send_repeated(session, '123', 'Olá', 7200, 2), 2)
        self.assertEqual(refreshes, [(3540, 'SYNTHETIC_REFRESH_TOKEN'), (7080, 'rotated_1'),
                                    (10620, 'rotated_2'), (14160, 'rotated_3')])
        self.assertEqual(session.refresh_token, 'rotated_4')

    def test_channel_response_schema(self):
        session = authorized_session()
        for payload in [None, [], {}, {'data': {}}, {'data': [None]}, {'data': [{}]}, {'data': [{'id': []}]}]:
            with self.subTest(payload=payload), patch.object(session, 'api', return_value=payload):
                with self.assertRaises(RuntimeError):
                    session.channel_id('tealzlol')
        with patch.object(session, 'api', return_value={'data': []}), self.assertRaises(ValueError):
            session.channel_id('tealzlol')

    def test_device_authorization_pending_slow_down_then_success(self):
        session = chat.TwitchSession('client')
        with patch('twitch_chat.request_json', side_effect=[
            device_info(), chat.TwitchError(400, 'authorization_pending'),
            chat.TwitchError(429, 'slow_down'),
            {'access_token': 'access', 'refresh_token': 'refresh', 'expires_in': 3600},
            token_info(expires_in=3600),
        ]) as request:
            session.login_browser()
        self.assertEqual(session.user_id, 'sender')
        self.assertEqual(self.clock.sleeps, [5, 5, 10])
        self.browser.assert_called_once_with(device_info()['verification_uri'])
        self.assertEqual(request.call_args_list[0].kwargs['form']['scopes'], chat.SCOPE)

    def test_device_authorization_expiration_has_no_extra_poll(self):
        with patch('twitch_chat.request_json', return_value=device_info(expires_in=5)) as request:
            with self.assertRaisesRegex(RuntimeError, 'expirou'):
                chat.TwitchSession('client').login_browser()
        request.assert_called_once()

    def test_activation_uri_allowlist(self):
        for uri in ['https://www.twitch.tv/activate', 'https://twitch.tv:443/activate?public=true&device-code=CODE']:
            self.assertEqual(chat.validate_activation_uri(uri), uri)
        for uri in [None, [], 'http://www.twitch.tv/activate', 'https://twitch.tv.evil.example/activate',
                    'https://evil.example/activate', 'https://www.twitch.tv:444/activate',
                    'https://user:password@www.twitch.tv/activate', 'https://www.twitch.tv/other',
                    'https://www.twitch.tv/activate\n', 'https://www.twitch.tv:bad/activate']:
            with self.subTest(uri=uri), self.assertRaises(RuntimeError):
                chat.validate_activation_uri(uri)

    def test_malformed_device_response_never_opens_browser_or_polls(self):
        for payload in [None, [], {}, device_info(verification_uri='https://evil.example/activate'),
                        device_info(user_code=['bad']), device_info(interval=0),
                        device_info(expires_in=float('inf')), device_info(device_code=None)]:
            with self.subTest(payload=payload), patch('twitch_chat.request_json', return_value=payload) as request:
                with self.assertRaises(RuntimeError):
                    chat.TwitchSession('client').login_browser()
                request.assert_called_once()
                self.browser.assert_not_called()


class TransportTests(OfflineTests):
    def test_refresh_error_identifies_operation_and_known_cause_without_secrets(self):
        url = chat.AUTH + 'token?access_token=SYNTHETIC_QUERY_SECRET'
        raw = json.dumps({'message': 'Invalid refresh token', 'debug': 'SYNTHETIC_RESPONSE_SECRET'}).encode()
        error = HTTPError(url, 400, 'SYNTHETIC_REASON', Message(), io.BytesIO(raw))
        with patch.object(chat.HTTP_CLIENT, 'open', side_effect=error) as opener:
            with self.assertRaises(chat.TwitchError) as caught:
                chat.request_json(url, form={'grant_type': 'refresh_token', 'refresh_token': 'SYNTHETIC_FORM_SECRET'})
        failure = caught.exception
        self.assertEqual(failure.status, 400)
        self.assertEqual(failure.operation, 'renovar autorização')
        self.assertEqual(failure.endpoint, 'id.twitch.tv/oauth2/token')
        self.assertEqual(failure.reason_code, 'invalid_refresh_token')
        self.assertIn('Conectar / trocar conta', str(failure))
        self.assertNotIn('SYNTHETIC_', str(failure))
        opener.assert_called_once()

    def test_other_http_operations_and_recovery_hints(self):
        cases = [
            (chat.AUTH + 'device', 400, 'Invalid client id', 'solicitar código de autorização', 'invalid_client'),
            (chat.AUTH + 'validate', 401, 'Invalid OAuth token', 'validar autorização', 'invalid_access_token'),
            (chat.API + 'users?login=private_channel', 403, 'unknown', 'localizar canal', 'unrecognized_response'),
            (chat.API + 'chat/messages', 429, 'unknown', 'enviar mensagem', 'unrecognized_response'),
            (chat.API + 'chat/messages', 503, 'unknown', 'enviar mensagem', 'unrecognized_response'),
        ]
        for url, status, message, operation, code in cases:
            error = HTTPError(url, status, 'remote', Message(), io.BytesIO(json.dumps({'message': message}).encode()))
            with self.subTest(status=status, operation=operation), patch.object(chat.HTTP_CLIENT, 'open', side_effect=error):
                with self.assertRaises(chat.TwitchError) as caught:
                    chat.request_json(url)
                self.assertEqual(caught.exception.operation, operation)
                self.assertEqual(caught.exception.reason_code, code)
                self.assertNotIn('private_channel', str(caught.exception))

    def test_network_failures_distinguish_cause_without_remote_text(self):
        cases = [
            (TimeoutError('SYNTHETIC_SECRET'), 'timeout'),
            (URLError(socket.gaierror(-2, 'SYNTHETIC_SECRET')), 'dns_error'),
            (URLError(ssl.SSLCertVerificationError(1, 'SYNTHETIC_SECRET')), 'tls_error'),
            (IncompleteRead(b'SYNTHETIC_SECRET'), 'incomplete_response'),
        ]
        for error, code in cases:
            with self.subTest(code=code), patch.object(chat.HTTP_CLIENT, 'open', side_effect=error) as opener:
                with self.assertRaises(chat.TwitchRequestError) as caught:
                    chat.request_json(chat.API + 'chat/messages', body={'message': 'Olá'})
                self.assertEqual(caught.exception.reason_code, code)
                self.assertEqual(caught.exception.operation, 'enviar mensagem')
                self.assertIn('pode ter chegado', str(caught.exception))
                self.assertNotIn('SYNTHETIC_', str(caught.exception))
                opener.assert_called_once()

    def test_malformed_success_response_keeps_operation_context(self):
        with patch.object(chat.HTTP_CLIENT, 'open', return_value=io.BytesIO(b'not json')):
            with self.assertRaises(chat.TwitchRequestError) as caught:
                chat.request_json(chat.AUTH + 'validate')
        self.assertEqual(caught.exception.reason_code, 'invalid_response')
        self.assertEqual(caught.exception.operation, 'validar autorização')

    def test_redirects_never_make_a_second_request(self):
        for status in [301, 302, 303, 307, 308]:
            for target in ['https://example.invalid/capture', 'http://example.invalid/capture', chat.API + 'other']:
                with self.subTest(status=status, target=target):
                    seen = []

                    class RedirectingHTTPS(HTTPSHandler):
                        def https_open(self, req):
                            seen.append(req)
                            headers = Message()
                            headers['Location'] = target
                            response = addinfourl(io.BytesIO(b'{}'), headers, req.full_url, status)
                            response.msg = 'Redirect'
                            return response

                    opener = build_opener(chat.RejectRedirects(), RedirectingHTTPS())
                    with patch.object(chat, 'HTTP_CLIENT', opener), self.assertRaisesRegex(RuntimeError, 'bloqueado'):
                        chat.request_json(chat.API + 'chat/messages',
                                          headers={'Authorization': 'Bearer SYNTHETIC_ACCESS_TOKEN'},
                                          body={'message': 'Olá'})
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(seen[0].host, 'api.twitch.tv')
                    self.assertNotIn('SYNTHETIC_ACCESS_TOKEN', self.output.getvalue() + self.errors.getvalue())

    def test_invalid_destinations_never_reach_transport(self):
        for url in ['http://api.twitch.tv/helix/users', 'https://api.twitch.tv.evil.example/helix/users',
                    'https://user@api.twitch.tv/helix/users', 'https://api.twitch.tv:444/helix/users',
                    'file:///config.json', 'https://api.twitch.tv/other', chat.API + 'users\n']:
            with self.subTest(url=url), patch.object(chat.HTTP_CLIENT, 'open') as opener:
                with self.assertRaises(RuntimeError):
                    chat.request_json(url)
                opener.assert_not_called()

    def test_success_response_and_request_body(self):
        with patch.object(chat.HTTP_CLIENT, 'open', return_value=io.BytesIO(b'{"data": []}')) as opener:
            self.assertEqual(chat.request_json(chat.API + 'chat/messages', body={'message': 'Olá'}), {'data': []})
        req = opener.call_args.args[0]
        self.assertEqual(json.loads(req.data), {'message': 'Olá'})
        self.assertEqual(req.get_header('Content-type'), 'application/json')
        self.assertEqual(opener.call_args.kwargs['timeout'], 20)

    def test_malformed_and_oversized_responses_are_controlled(self):
        for raw in [b'null', b'[]', b'not json', b'\xff', b'x' * (chat.MAX_RESPONSE_BYTES + 1),
                    b'{"x":' + b'[' * 2000 + b'0' + b']' * 2000]:
            with self.subTest(size=len(raw)), patch.object(chat.HTTP_CLIENT, 'open', return_value=io.BytesIO(raw)):
                with self.assertRaisesRegex(RuntimeError, 'Resposta inv'):
                    chat.request_json(chat.AUTH + 'validate')

    def test_http_errors_never_echo_remote_secrets(self):
        for raw in [b'{"message":"SYNTHETIC_ACCESS_TOKEN\\u001b[2J"}', b'[]', b'null', b'not json',
                    b'{"error_description":{"token":"SYNTHETIC_REFRESH_TOKEN"}}']:
            error = HTTPError(chat.AUTH + 'token', 400, 'remote reason', Message(), io.BytesIO(raw))
            with self.subTest(raw=raw), patch.object(chat.HTTP_CLIENT, 'open', side_effect=error):
                with self.assertRaises(chat.TwitchError) as caught:
                    chat.request_json(chat.AUTH + 'token')
                self.assertNotIn('SYNTHETIC_', str(caught.exception))
                self.assertNotIn('\x1b', str(caught.exception))

    def test_device_pending_and_slow_down_codes_remain_available(self):
        for code in ['authorization_pending', 'slow_down']:
            error = HTTPError(chat.AUTH + 'token', 400, 'error', Message(), io.BytesIO(json.dumps({'message': code}).encode()))
            with self.subTest(code=code), patch.object(chat.HTTP_CLIENT, 'open', side_effect=error):
                with self.assertRaises(chat.TwitchError) as caught:
                    chat.request_json(chat.AUTH + 'token')
                self.assertEqual(caught.exception.message, code)

    def test_network_and_http_failures_never_retry_send(self):
        failures = [URLError('SYNTHETIC_ACCESS_TOKEN'), TimeoutError(), IncompleteRead(b'partial'),
                    HTTPError(chat.API + 'chat/messages', 429, 'limit', Message(), io.BytesIO(b'{}'))]
        for failure in failures:
            self.clock.sleeps.clear()
            with self.subTest(failure=type(failure).__name__), patch.object(chat.HTTP_CLIENT, 'open', side_effect=failure) as opener:
                session = authorized_session()
                with self.assertRaises(RuntimeError) as caught:
                    chat.send_repeated(session, '123', 'Olá', 40, 0)
                opener.assert_called_once()
                self.assertIsNone(session.token)
                self.assertNotIn('SYNTHETIC_ACCESS_TOKEN', str(caught.exception))
                self.assertEqual(self.clock.sleeps, [40])


class MainTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.patched('twitch_chat.load_client_id', return_value='client')
        self.session = self.patched('twitch_chat.TwitchSession').return_value
        self.session.login = 'me'
        self.session.channel_id.return_value = '123'
        self.repeat = self.patched('twitch_chat.send_repeated')

    def test_enter_no_and_other_answers_cancel_without_sending(self):
        for answer in ['', 'n', 'sim', 'yes']:
            with self.subTest(answer=answer), patch('builtins.input', side_effect=['tealzlol', 'Olá', '40', '1', answer]):
                chat.main()
                self.repeat.assert_not_called()
                self.session.send.assert_not_called()

    def test_confirmation_sees_full_summary_before_any_send(self):
        answers = iter(['tealzlol', 'Olá', '', '', 's'])
        calls = []

        def input_after_summary(prompt):
            calls.append(prompt)
            self.repeat.assert_not_called()
            self.session.send.assert_not_called()
            if len(calls) == 5:
                text = self.output.getvalue()
                for expected in ['Conta: me', 'tealzlol', 'Mensagem: Olá', 'Intervalo aleatório: 60 a 960 s',
                                 'O primeiro envio também aguarda', 'pausa de 1 hora', 'Envios: 10', 'Shared Chat']:
                    self.assertIn(expected, text)
                self.session.login_browser.assert_called_once()
                self.session.channel_id.assert_called_once_with('tealzlol')
            return next(answers)

        with patch('builtins.input', side_effect=input_after_summary):
            chat.main()
        self.repeat.assert_called_once_with(self.session, '123', 'Olá', 60, 10)

    def test_initial_volume_warning_only_for_over_100_and_continuous(self):
        for count in ['100', '101', '0']:
            self.output.seek(0)
            self.output.truncate(0)
            with self.subTest(count=count), patch('builtins.input', side_effect=['tealzlol', 'Olá', '40', count, 'n']):
                chat.main()
            self.assertEqual('Não haverá parada automática por volume' in self.output.getvalue(), count != '100')
        self.repeat.assert_not_called()

    def test_cancel_during_confirmation_never_sends(self):
        for interruption in [KeyboardInterrupt(), EOFError()]:
            with self.subTest(interruption=type(interruption).__name__):
                with patch('builtins.input', side_effect=['tealzlol', 'Olá', '40', '1', interruption]):
                    with self.assertRaises(type(interruption)):
                        chat.main()
                self.repeat.assert_not_called()
                self.session.send.assert_not_called()


class ConfigTests(OfflineTests):
    def test_environment_client_id_has_priority_over_config(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            config_path = Path(directory) / 'config.json'
            config_path.write_text('{"client_id": "file_client"}', encoding='utf-8')
            with patch.object(chat, 'CONFIG_PATH', config_path), patch.dict(os.environ, {'TWITCH_CLIENT_ID': ' env_client '}):
                self.assertEqual(chat.load_client_id(), 'env_client')

    def test_end_to_end_mocked_run_saves_only_client_id_and_never_prints_tokens(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            config_path = Path(directory) / 'config.json'
            with patch.object(chat, 'CONFIG_PATH', config_path), patch.dict(os.environ, {'TWITCH_CLIENT_ID': ''}), \
                    patch('builtins.input', side_effect=['tealzlol', 'Olá', '40', '1', 'client', 's']), \
                    patch('twitch_chat.request_json', side_effect=[
                        device_info(),
                        {'access_token': 'SYNTHETIC_ACCESS_TOKEN', 'refresh_token': 'SYNTHETIC_REFRESH_TOKEN', 'expires_in': 3600},
                        token_info(expires_in=3600), {'data': [{'id': '123'}]},
                        {'data': [{'is_sent': True}]},
                    ]) as request:
                chat.main()
            self.assertEqual(json.loads(config_path.read_text(encoding='utf-8')), {'client_id': 'client'})
            self.assertEqual([path.name for path in Path(directory).iterdir()], ['config.json'])
            self.assertEqual(request.call_count, 5)
            output = self.output.getvalue() + self.errors.getvalue()
            for secret in ['SYNTHETIC_ACCESS_TOKEN', 'SYNTHETIC_REFRESH_TOKEN', 'SYNTHETIC_DEVICE_CODE']:
                self.assertNotIn(secret, output)


if __name__ == '__main__':
    unittest.main()
