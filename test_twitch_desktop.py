import io
import json
import os
import queue
import random
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import twitch_chat as chat
from twitch_runtime import CliServices, Controller, PersistentSession, RunSettings, parse_minutes, run_cli
from twitch_storage import CredentialStore, DailyLog, ProjectLock, SettingsStore, _dpapi
from test_twitch_chat import OfflineTests, token_info


class TemporaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone(timedelta(hours=-3)))
        self.log = DailyLog(self.directory, now=lambda: self.now, day_hours=lambda day: 24)


class LogTests(TemporaryTests):
    def test_rollover_notifies_interface_even_without_new_messages(self):
        days = []
        self.log.on_day = days.append
        self.log.rollover()
        self.now += timedelta(days=1)
        self.log.rollover()
        self.assertEqual(days[-1], self.now.date())
        self.assertEqual(len(days), 2)

    def test_reopen_and_consolidate_multiple_runs_with_actual_gaps(self):
        self.log.record('start', 'Início')
        self.log.record('sent', 'Mensagem enviada', message='Olá | **teste**', channel='canal', account='bot')
        self.now += timedelta(hours=1)
        self.log.record('stop', 'Parada')
        reopened = DailyLog(self.directory, now=lambda: self.now, day_hours=lambda day: 24)
        reopened.record('sent', 'Mensagem enviada', message='Outra mensagem')
        self.assertEqual(len(reopened.today_records()), 4)
        self.now += timedelta(days=1)
        reopened.rollover()
        text = (self.directory / 'twitch-log-2026-12-21.md').read_text(encoding='utf-8')
        self.assertIn('Total de mensagens confirmadas: 2', text)
        self.assertIn('Frequência média: 0.0833 mensagens/h', text)
        self.assertIn('Tempo médio entre mensagens: 3600.00 s', text)
        self.assertNotIn('canal', text)
        self.assertNotIn('Olá', text)
        self.assertEqual(len(text.strip().splitlines()), 5)
        self.assertTrue((self.directory / 'twitch-log-2026-12-22.md').exists())

    def test_zero_and_one_message_have_no_average_gap(self):
        for total in [0, 1]:
            self.now += timedelta(days=1)
            day = self.now.date()
            self.log.record('start', 'Início')
            if total:
                self.log.record('sent', 'Enviada')
            self.now += timedelta(days=1)
            self.log.rollover()
            text = self.log.path(day).read_text(encoding='utf-8')
            self.assertIn(f'Total de mensagens confirmadas: {total}', text)
            self.assertIn('Tempo médio entre mensagens: não disponível', text)

    def test_multiple_missed_days_are_compacted_idempotently(self):
        self.log.record('sent', 'Primeira')
        self.now += timedelta(days=1)
        self.log.record('sent', 'Segunda')
        self.now += timedelta(days=4)
        reopened = DailyLog(self.directory, now=lambda: self.now)
        reopened.rollover()
        summaries = {path: path.read_bytes() for path in self.directory.glob('twitch-log-2026-12-2[12].md')}
        self.now += timedelta(days=1)
        reopened.rollover()
        self.assertTrue(all(path.read_bytes() == content for path, content in summaries.items()))
        self.assertEqual(list(self.directory.glob('*.tmp')), [])

    def test_invalid_old_log_preserved_and_warned(self):
        path = self.directory / 'twitch-log-2026-12-20.md'
        path.write_text('conteúdo desconhecido', encoding='utf-8')
        events = []
        self.log.on_event = events.append
        self.log.rollover()
        self.assertEqual(path.read_text(encoding='utf-8'), 'conteúdo desconhecido')
        self.assertEqual(events[0]['event'], 'warning')
        self.log.record('application', 'Aberto')

    def test_invalid_current_log_prevents_append(self):
        path = self.log.path(self.now.date())
        path.write_text('corrompido', encoding='utf-8')
        with self.assertRaises(RuntimeError):
            self.log.record('sent', 'Enviada')
        self.assertEqual(path.read_text(encoding='utf-8'), 'corrompido')

    def test_atomic_replace_failure_preserves_details(self):
        self.log.record('sent', 'Detalhes importantes')
        path = self.log.path(self.now.date())
        original = path.read_bytes()
        self.now += timedelta(days=1)
        with patch('twitch_storage.os.replace', side_effect=OSError('disco')):
            with self.assertRaises(RuntimeError):
                self.log.rollover()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.directory.glob('*.tmp')), [])

    def test_actual_day_length_is_used_for_frequency(self):
        self.log.day_hours = lambda day: 23
        for _ in range(23):
            self.log.record('sent', 'Enviada')
        day = self.now.date()
        self.now += timedelta(days=1)
        self.log.rollover()
        self.assertIn('Frequência média: 1.0000 mensagens/h', self.log.path(day).read_text(encoding='utf-8'))

    def test_failed_send_does_not_count(self):
        self.log.record('error', 'Resultado de envio inconclusivo')
        day = self.now.date()
        self.now += timedelta(days=1)
        self.log.rollover()
        self.assertIn('Total de mensagens confirmadas: 0', self.log.path(day).read_text(encoding='utf-8'))


class PersistenceTests(TemporaryTests):
    def test_settings_preserve_existing_keys(self):
        store = SettingsStore(self.directory / 'config.json')
        store.save({'client_id': 'client', 'channel': 'canal'})
        store.save({'message': 'Olá'})
        self.assertEqual(store.load(), {'client_id': 'client', 'channel': 'canal', 'message': 'Olá'})

    def test_invalid_config_is_not_overwritten(self):
        path = self.directory / 'config.json'
        path.write_text('bad json', encoding='utf-8')
        with self.assertRaises(RuntimeError):
            SettingsStore(path).save({'client_id': 'client'})
        self.assertEqual(path.read_text(encoding='utf-8'), 'bad json')

    def test_credentials_use_protection_and_client_binding(self):
        store = CredentialStore(self.directory / 'auth.dat', protect=lambda raw: raw[::-1], unprotect=lambda raw: raw[::-1])
        value = dict(client_id='client', access_token='SECRET_ACCESS', refresh_token='SECRET_REFRESH', user_id='bot')
        store.save(value)
        self.assertNotIn(b'SECRET_ACCESS', store.path.read_bytes())
        self.assertEqual(store.load('client'), value)
        self.assertIsNone(store.load('other'))
        store.delete()
        self.assertIsNone(store.load('client'))

    @unittest.skipUnless(os.name == 'nt', 'DPAPI é específica do Windows')
    def test_windows_dpapi_roundtrip(self):
        value = b'SYNTHETIC_ONLY_NOT_A_REAL_TOKEN'
        protected = _dpapi(value)
        self.assertNotIn(value, protected)
        self.assertEqual(_dpapi(protected, decrypt=True), value)

    def test_single_instance_lock_is_released(self):
        with ProjectLock(self.directory):
            with self.assertRaises(RuntimeError):
                with ProjectLock(self.directory):
                    self.fail('Segunda instância foi permitida')
        with ProjectLock(self.directory):
            pass


class PersistentSessionTests(OfflineTests):
    def session(self, expiry=99999999999):
        store = Mock()
        store.load.return_value = dict(client_id='client', access_token='SYNTHETIC_ACCESS',
                                       refresh_token='SYNTHETIC_REFRESH', user_id='sender', expires_at=expiry)
        return PersistentSession('client', store, Mock())

    def test_restore_validates_without_browser(self):
        session = self.session()
        with patch('twitch_chat.request_json', return_value=token_info()) as request:
            self.assertTrue(session.restore())
        request.assert_called_once()
        self.browser.assert_not_called()
        self.assertEqual(session.login, 'me')

    def test_expired_saved_token_refreshes_and_saves_rotation(self):
        session = self.session(expiry=0)
        with patch('twitch_chat.request_json', side_effect=[
                dict(access_token='NEW_ACCESS', refresh_token='NEW_REFRESH', expires_in=3600), token_info()]):
            self.assertTrue(session.restore())
        self.assertEqual(session.store.save.call_args.args[0]['refresh_token'], 'NEW_REFRESH')
        self.browser.assert_not_called()

    def test_network_failure_retains_saved_credentials(self):
        session = self.session()
        with patch('twitch_chat.request_json', side_effect=RuntimeError('Falha de conexão')):
            with self.assertRaises(RuntimeError):
                session.restore()
        session.store.delete.assert_not_called()
        self.assertIsNone(session.token)

    def test_invalid_authorization_removes_saved_credentials(self):
        session = self.session()
        with patch('twitch_chat.request_json', side_effect=chat.TwitchError(401, 'inválido')):
            with self.assertRaises(chat.TwitchError):
                session.restore()
        session.store.delete.assert_called_once()

    def test_rotated_refresh_survives_network_failure_on_validation(self):
        session = self.session(expiry=0)
        with patch('twitch_chat.request_json', side_effect=[
                dict(access_token='NEW_ACCESS', refresh_token='NEW_REFRESH', expires_in=3600), RuntimeError('rede')]):
            with self.assertRaises(RuntimeError):
                session.restore()
        self.assertEqual(session.store.save.call_args.args[0]['refresh_token'], 'NEW_REFRESH')
        session.store.delete.assert_not_called()

    def test_early_refresh_persists_rotation_before_validating(self):
        session = self.session()
        with patch('twitch_chat.request_json', return_value=token_info()):
            session.restore()
        with patch('twitch_chat.request_json', side_effect=[
            dict(access_token='NEW_ACCESS', refresh_token='NEW_REFRESH', expires_in=3600),
            RuntimeError('Falha de conexão'),
        ]) as request:
            with self.assertRaises(RuntimeError):
                session.ensure_session(force_refresh=True)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(session.store.save.call_args.args[0]['refresh_token'], 'NEW_REFRESH')
        session.store.delete.assert_not_called()
        session.log.assert_called()

    def test_missing_secret_during_early_refresh_has_guidance_and_no_retry(self):
        session = self.session()
        with patch('twitch_chat.request_json', return_value=token_info()):
            session.restore()
        error = HTTPError(chat.AUTH + 'token', 400, 'error', Message(),
                          io.BytesIO(b'{"message":"missing client secret"}'))
        with patch.object(chat.HTTP_CLIENT, 'open', side_effect=error) as opener:
            with self.assertRaises(chat.TwitchError) as caught:
                session.ensure_session(force_refresh=True)
        self.assertEqual(caught.exception.reason_code, 'missing_client_secret')
        self.assertEqual(caught.exception.operation, 'renovar autorização')
        self.assertIn('Público', str(caught.exception))
        self.assertIn('Conectar / trocar conta', str(caught.exception))
        opener.assert_called_once()
        session.store.delete.assert_called_once()
        self.assertIsNone(session.token)
        self.assertIsNone(session.refresh_token)
        self.assertNotIn('SYNTHETIC_', str(caught.exception))


class IntervalDrawingTests(unittest.TestCase):
    def test_first_draw_uses_full_range(self):
        with patch('twitch_chat.random.uniform', return_value=632) as draw:
            self.assertEqual(chat.draw_interval(600, 1500), 632)
        draw.assert_called_once_with(600, 1500)

    def test_only_the_immediately_previous_minute_is_excluded(self):
        with patch('twitch_chat.random.uniform', side_effect=lambda lower, upper: lower):
            previous = None
            minutes = []
            for _ in range(5):
                delay = chat.draw_interval(600, 1500, previous)
                previous = int(delay // 60)
                minutes.append(previous)
        self.assertEqual(minutes, [10, 11, 10, 11, 10])

    def test_many_draws_stay_in_range_and_never_repeat_consecutive_minutes(self):
        generator = random.Random(2026)
        for minimum, maximum in [(600, 1500), (632, 702), (40, 940), (659.5, 660.5)]:
            with self.subTest(minimum=minimum, maximum=maximum), \
                    patch('twitch_chat.random.uniform', side_effect=generator.uniform):
                previous = None
                for _ in range(500):
                    delay = chat.draw_interval(minimum, maximum, previous)
                    self.assertGreaterEqual(delay, minimum)
                    self.assertLessEqual(delay, maximum)
                    minute = int(delay // 60)
                    self.assertNotEqual(minute, previous)
                    previous = minute

    def test_upper_endpoint_can_supply_alternative_minute(self):
        with patch('twitch_chat.random.uniform', side_effect=lambda lower, upper: upper):
            self.assertEqual(chat.draw_interval(600, 660, 10), 660)
            delay = chat.draw_interval(600, 660, 11)
        self.assertLess(delay, 660)
        self.assertEqual(int(delay // 60), 10)

    def test_previous_minute_outside_new_range_does_not_restrict_it(self):
        for previous in [3, 30]:
            with self.subTest(previous=previous), patch('twitch_chat.random.uniform', return_value=632) as draw:
                self.assertEqual(chat.draw_interval(600, 1500, previous), 632)
                draw.assert_called_once_with(600, 1500)

    def test_fixed_mode_still_allows_the_same_minute(self):
        with patch('twitch_chat.random.uniform', return_value=600):
            self.assertEqual(chat.draw_interval(600, 600, 10), 600)

    def test_random_range_with_one_minute_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'dois minutos'):
            chat.validate_extra(20, 600)
        self.assertEqual(chat.validate_extra(0, 600), 0)
        self.assertEqual(chat.validate_extra(60, 600), 60)


class LiveScheduleTests(OfflineTests):
    def test_minute_exclusion_continues_across_batch_pause(self):
        events = []
        chat.send_repeated(Mock(), 'canal', 'Olá', 600, 4, pause=120,
                           on_event=lambda kind, description, **data: events.append((kind, data)))
        self.assertEqual([data['seconds'] for kind, data in events if kind == 'wait'], [600, 660, 600, 660])

    def test_live_range_changes_still_exclude_previous_minute(self):
        current = ['Olá', 600, 900]
        session = Mock()
        events = []
        session.send.side_effect = lambda *args: current.__setitem__(slice(None), ['Olá', 620, 50])
        chat.send_repeated(session, 'canal', 'Olá', 600, 3, settings=lambda: tuple(current),
                           on_event=lambda kind, description, **data: events.append((kind, data)))
        self.assertEqual([data['seconds'] for kind, data in events if kind == 'wait'], [600, 660, 620])

    def test_logs_show_minutes_and_seconds_without_decimal_rounding(self):
        self.random_delay.side_effect = [632, 674]
        descriptions = []
        chat.send_repeated(Mock(), 'canal', 'Olá', 600, 2,
                           on_event=lambda kind, description, **data: descriptions.append(description) if kind == 'wait' else None)
        self.assertEqual(descriptions, ['Espera sorteada: 10 min 32 s.', 'Espera sorteada: 11 min 14 s.'])

    def test_invalid_narrow_random_range_never_sends(self):
        session = Mock()
        with self.assertRaisesRegex(ValueError, 'dois minutos'):
            chat.send_repeated(session, 'canal', 'Olá', 600, 2, extra=20)
        session.send.assert_not_called()

    def test_configurable_pause_repeats_between_groups(self):
        session = Mock()
        sends = []
        session.send.side_effect = lambda *args: sends.append(self.clock.now)
        chat.send_repeated(session, 'canal', 'Olá', 40, 7, extra=0, pause=120)
        self.assertEqual(sends, [40, 80, 120, 280, 320, 360, 520])

    def test_pause_changed_before_third_send_applies_to_next_pause(self):
        session = Mock()
        sends = []
        pause = [120]
        def tick():
            if self.clock.now >= 100:
                pause[0] = 300
        session.send.side_effect = lambda *args: sends.append(self.clock.now)
        chat.send_repeated(session, 'canal', 'Olá', 40, 4, extra=0, pause=120,
                           pause_settings=lambda: pause[0], tick=tick)
        self.assertEqual(sends, [40, 80, 120, 460])

    def test_pause_edited_while_waiting_keeps_current_pause_and_changes_next(self):
        session = Mock()
        sends = []
        pause = [120]
        def tick():
            if self.clock.now >= 180:
                pause[0] = 300
        session.send.side_effect = lambda *args: sends.append(self.clock.now)
        chat.send_repeated(session, 'canal', 'Olá', 40, 7, extra=0, pause=120,
                           pause_settings=lambda: pause[0], tick=tick)
        self.assertEqual(sends, [40, 80, 120, 280, 320, 360, 700])

    def test_zero_pause_keeps_only_random_intervals(self):
        session = Mock()
        sends = []
        session.send.side_effect = lambda *args: sends.append(self.clock.now)
        chat.send_repeated(session, 'canal', 'Olá', 40, 4, extra=0, pause=0)
        self.assertEqual(sends, [40, 80, 120, 160])

    def test_invalid_pause_never_sends(self):
        for pause in [-1, float('nan'), float('inf'), True, '60', 10 ** 1000]:
            with self.subTest(pause=pause):
                session = Mock()
                with self.assertRaises(ValueError):
                    chat.send_repeated(session, 'canal', 'Olá', 40, 1, pause=pause)
                session.send.assert_not_called()

    def test_live_time_edit_preserves_full_hour_pause(self):
        session = Mock()
        current = ['Olá', 40, 0]
        sends = []
        def tick():
            if self.clock.now >= 180:
                current[1] = 80
        session.send.side_effect = lambda *args: sends.append(self.clock.now)
        chat.send_repeated(session, 'canal', 'Olá', 40, 4, extra=0, tick=tick, settings=lambda: tuple(current))
        self.assertEqual(sends, [40, 80, 120, 3800])

    def test_live_edit_changes_message_and_next_draw_without_restarting_wait(self):
        session = Mock()
        current = ['Antes', 40, 0]
        starts = []
        applied = False

        def tick():
            nonlocal applied
            if self.clock.now >= 20 and not applied:
                current[:] = ['Depois', 80, 0]
                applied = True

        session.send.side_effect = lambda channel, message: starts.append((self.clock.now, message))
        chat.send_repeated(session, 'canal', 'Antes', 40, 2, extra=0, tick=tick, settings=lambda: tuple(current))
        self.assertEqual(starts, [(40, 'Depois'), (120, 'Depois')])
        self.assertEqual([call.args for call in self.random_delay.call_args_list], [(40, 40), (80, 80)])

    def test_stop_event_cancels_before_first_send(self):
        stop = threading.Event()
        stop.set()
        session = Mock()
        with self.assertRaises(chat.Cancelled):
            chat.send_repeated(session, 'canal', 'Olá', 40, 0, stop_event=stop)
        session.send.assert_not_called()

    def test_cancellable_wait_wakes_and_never_sends(self):
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.return_value = True
        session = Mock()
        with self.assertRaises(chat.Cancelled):
            chat.send_repeated(session, 'canal', 'Olá', 40, 1, stop_event=stop)
        session.send.assert_not_called()
        stop.wait.assert_called_once_with(1)

    def test_log_write_failure_after_success_prevents_additional_send(self):
        session = Mock()
        def record(kind, description, **data):
            if kind == 'sent':
                raise RuntimeError('Falha ao gravar diário')
        with self.assertRaises(RuntimeError):
            chat.send_repeated(session, 'canal', 'Olá', 40, 0, on_event=record)
        session.send.assert_called_once()

    def test_invalid_extra_never_sends(self):
        for extra in [-1, float('inf'), float('nan'), True, '15']:
            with self.subTest(extra=extra):
                session = Mock()
                with self.assertRaises(ValueError):
                    chat.send_repeated(session, 'canal', 'Olá', 40, 1, extra=extra)
                session.send.assert_not_called()


class ControllerTests(TemporaryTests):
    def setUp(self):
        super().setUp()
        self.controller = Controller(self.directory, now=lambda: self.now)
        self.settings = RunSettings('client', 'canal', 'Olá', 60, 900, 10)

    def test_incompatible_refresh_stops_before_channel_lookup_and_scheduling(self):
        session = Mock()
        session.ensure_session.side_effect = chat.TwitchError(400, 'missing client secret')
        with patch.object(self.controller, '_connect', return_value=session), \
                patch('twitch_chat.send_repeated') as repeat:
            with self.assertRaises(chat.TwitchError):
                self.controller._run(self.settings)
        session.ensure_session.assert_called_once_with(force_refresh=True)
        session.channel_id.assert_not_called()
        session.send.assert_not_called()
        repeat.assert_not_called()
        self.assertEqual(self.controller.state, 'Verificando renovação')
        self.assertFalse(any(record['event'] == 'start' for record in self.controller.log.today_records()))

    def test_cli_does_not_schedule_when_early_refresh_fails(self):
        services = CliServices(self.directory)
        session = Mock()
        session.ensure_session.side_effect = chat.TwitchError(400, 'missing client secret')
        with patch('twitch_chat.send_repeated') as repeat:
            with self.assertRaises(chat.TwitchError):
                services.run(session, 'canal', '123', 'Olá', 60, 1)
        session.ensure_session.assert_called_once_with(force_refresh=True)
        repeat.assert_not_called()
        session.send.assert_not_called()

    def test_http_failure_records_safe_diagnostic_and_reference_in_notice(self):
        self.controller._status('Aguardando', 999)
        url = chat.AUTH + 'token?refresh_token=SYNTHETIC_QUERY_SECRET'
        error = HTTPError(url, 400, 'SYNTHETIC_REASON', Message(),
                          io.BytesIO(b'{"message":"Invalid refresh token","extra":"SYNTHETIC_RESPONSE_SECRET"}'))
        with patch.object(chat.HTTP_CLIENT, 'open', side_effect=error):
            try:
                chat.request_json(url, form={'grant_type': 'refresh_token', 'refresh_token': 'SYNTHETIC_FORM_SECRET'})
            except chat.TwitchError as exc:
                self.controller._failure(exc)
        records = self.controller.log.today_records()
        self.assertEqual(len(records), 1)
        record = records[0]
        diagnostic = record['data']['diagnostic']
        self.assertEqual(record['event'], 'error')
        self.assertEqual(diagnostic['operation'], 'renovar autorização')
        self.assertEqual(diagnostic['status'], 400)
        self.assertEqual(diagnostic['stage'], 'Aguardando')
        self.assertEqual(diagnostic['reason_code'], 'invalid_refresh_token')
        self.assertRegex(diagnostic['reference'], r'^[a-f0-9]{12}$')
        self.assertTrue(any('twitch_chat.py:' in frame and 'request_json' in frame for frame in diagnostic['frames']))
        text = self.controller.log.path(self.now.date()).read_text(encoding='utf-8')
        self.assertNotIn('SYNTHETIC_', text)
        self.assertNotIn(str(self.directory), text)
        events = list(self.controller.events.queue)
        notices = [value for kind, value in events if kind == 'notice']
        self.assertIn(diagnostic['reference'], notices[0])
        self.assertIn('Conectar / trocar conta', notices[0])
        self.assertEqual(self.controller.state, 'Erro')

    def test_unexpected_failure_logs_type_and_frames_without_values_or_exception_text(self):
        private_value = 'SYNTHETIC_ACCESS_TOKEN'
        try:
            raise KeyError(private_value)
        except KeyError as exc:
            self.controller._failure(exc)
        record = self.controller.log.today_records()[0]['data']
        self.assertEqual(record['diagnostic']['exception_type'], 'KeyError')
        self.assertTrue(record['diagnostic']['frames'])
        self.assertNotIn(private_value, json.dumps(record))
        self.assertIn('Falha interna (KeyError)', record['description'])

    def test_cli_also_logs_safe_diagnostic_before_reporting_error(self):
        with patch('twitch_runtime.ROOT', self.directory), \
                patch('twitch_chat.main', side_effect=KeyError('SYNTHETIC_SECRET')):
            with self.assertRaises(RuntimeError) as caught:
                run_cli()
        self.assertNotIn('SYNTHETIC_', str(caught.exception))
        data = DailyLog(self.directory).today_records()[0]['data']
        self.assertEqual(data['diagnostic']['exception_type'], 'KeyError')
        self.assertEqual(data['diagnostic']['stage'], 'Terminal')
        self.assertIn(data['diagnostic']['reference'], str(caught.exception))

    def test_diagnostic_log_failure_still_reports_error_without_restarting(self):
        with patch.object(self.controller.log, 'record', side_effect=RuntimeError('diário indisponível')):
            self.controller._failure(chat.TwitchError(400, 'Requisição recusada.'))
        self.assertTrue(self.controller.log_failed)
        self.assertEqual(self.controller.state, 'Erro')
        self.assertTrue(any(kind == 'notice' and 'Referência:' in value
                            for kind, value in self.controller.events.queue))

    def test_worker_remains_available_after_http_error_without_automatic_retry(self):
        session = Mock(client_id='client', login='bot', token='SYNTHETIC_ONLY')
        session.restore.return_value = False
        session.channel_id.return_value = '123'
        session.send.side_effect = chat.TwitchError(400, 'Requisição recusada.',
                                                  operation='enviar mensagem', endpoint='api.twitch.tv/helix/chat/messages')
        self.controller.session_factory = lambda *args: session

        def await_ready():
            while True:
                kind, value = self.controller.events.get(timeout=3)
                if kind == 'ready':
                    return
                self.assertNotEqual(kind, 'closed')

        def simulated_wait(deadline, session=None, **options):
            if options.get('tick'):
                options['tick']()

        with patch.dict(os.environ, {'TWITCH_CLIENT_ID': ''}), \
                patch('socket.socket', side_effect=AssertionError('Rede real proibida')), \
                patch('twitch_chat.wait_until', side_effect=simulated_wait):
            self.controller.launch()
            try:
                await_ready()
                self.controller.submit('start', replace(self.settings, count=1))
                await_ready()
                session.send.assert_called_once()
                self.assertTrue(self.controller.thread.is_alive())
                errors = [r for r in self.controller.log.today_records() if r['event'] == 'error']
                self.assertEqual(len(errors), 1)
                self.assertEqual(errors[0]['data']['diagnostic']['status'], 400)
                session.send.side_effect = None
                self.controller.submit('start', replace(self.settings, count=1))
                await_ready()
                self.assertEqual(session.send.call_count, 2)
            finally:
                self.controller.close()
                self.controller.thread.join(timeout=3)
        self.assertFalse(self.controller.thread.is_alive())

    def test_apply_rejects_channel_change_and_keeps_previous_settings(self):
        self.controller.active = self.settings
        self.controller.submit('apply', replace(self.settings, channel='outro'))
        self.controller._tick()
        self.assertEqual(self.controller.active, self.settings)
        notices = list(self.controller.events.queue)
        self.assertTrue(any(kind == 'notice' for kind, _ in notices))

    def test_apply_saves_message_and_time_together(self):
        self.controller.active = self.settings
        updated = replace(self.settings, message='Nova', minimum=120, extra=300, pause=1800)
        self.controller.submit('apply', updated)
        self.controller._tick()
        self.assertEqual(self.controller.active, updated)
        self.assertEqual(self.controller.config.load()['message'], 'Nova')
        self.assertEqual(self.controller.config.load()['pause_seconds'], 1800)

    def test_stop_before_worker_picks_up_start_is_not_lost(self):
        self.controller.submit('start', self.settings)
        self.controller.stop()
        self.assertTrue(self.controller.stop_event.is_set())

    def test_idle_tick_consolidates_without_sending(self):
        self.controller.log.record('sent', 'Enviada')
        self.now += timedelta(days=1)
        self.controller._tick()
        self.assertIn('Total de mensagens confirmadas: 1',
                      (self.directory / 'twitch-log-2026-12-21.md').read_text(encoding='utf-8'))

    def test_close_before_launch_never_connects(self):
        self.controller.session_factory = Mock()
        self.controller.close()
        self.controller.launch()
        self.controller.thread.join(timeout=3)
        self.assertFalse(self.controller.thread.is_alive())
        self.controller.session_factory.assert_not_called()

    def test_validation_uses_minutes_with_comma(self):
        self.assertEqual(parse_minutes('1,5'), 90)
        with self.assertRaises(ValueError):
            parse_minutes('inf')
        with self.assertRaises(ValueError):
            replace(self.settings, minimum=39).validated()

    def test_worker_runs_and_logs_confirmed_send_then_closes(self):
        session = Mock(client_id='client', login='bot', token='SYNTHETIC_ONLY')
        session.restore.return_value = False
        session.channel_id.return_value = '123'
        self.controller.session_factory = lambda *args: session
        def await_ready():
            while True:
                kind, value = self.controller.events.get(timeout=3)
                if kind == 'ready':
                    return
                if kind == 'closed':
                    self.fail('Worker encerrou antes de ficar pronto')
        def simulated_wait(deadline, session=None, **options):
            if options.get('tick'):
                options['tick']()
        with patch.dict(os.environ, {'TWITCH_CLIENT_ID': ''}), \
                patch('socket.socket', side_effect=AssertionError('Rede real proibida')), \
                patch('twitch_chat.wait_until', side_effect=simulated_wait):
            self.controller.launch()
            try:
                await_ready()
                self.controller.submit('start', replace(self.settings, count=1))
                await_ready()
            finally:
                self.controller.close()
                self.controller.thread.join(timeout=3)
        self.assertFalse(self.controller.thread.is_alive())
        session.send.assert_called_once_with('123', 'Olá')
        sent = [record for record in self.controller.log.today_records() if record['event'] == 'sent']
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['data']['channel'], 'canal')
        self.assertEqual(sent[0]['data']['account'], 'bot')


if __name__ == '__main__':
    unittest.main()
