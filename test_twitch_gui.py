"""Verificações locais da janela, sem iniciar worker, login ou rede."""

import tempfile
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path

from twitch_gui import TwitchWindow, load_fonts, release_fonts
from twitch_runtime import Controller


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.font_paths = load_fonts()

    @classmethod
    def tearDownClass(cls):
        release_fonts(cls.font_paths)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = None

    def tearDown(self):
        if self.root is not None:
            self.destroy_root()

    def destroy_root(self):
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()
        self.root = None

    def window(self, scale=1):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest('Display Tk indisponível')
        self.root.tk.call('tk', 'scaling', (96 / 72) * scale)
        controller = Controller(Path(self.temporary.name))
        window = TwitchWindow(self.root, controller)
        controller.events.put(('ready', None))
        window._poll()
        self.root.update()
        return window

    def test_window_starts_idle_with_editable_config_and_no_worker(self):
        window = self.window()
        self.assertFalse(window.busy)
        self.assertFalse(window.running)
        self.assertIsNone(window.controller.thread)
        self.assertTrue(window.stop_button.instate(['disabled']))
        self.assertTrue(window.apply_button.instate(['disabled']))
        self.assertTrue(all(entry.instate(['!disabled']) for entry in window.locked))
        if self.font_paths:
            self.assertEqual(window.family, 'Roboto')

    def test_start_locks_channel_and_client_but_keeps_message_editable(self):
        window = self.window()
        window.variables['client_id'].set('client')
        window.variables['channel'].set('canal')
        window.message.insert('1.0', 'Olá')
        window.start()
        self.assertTrue(window.running)
        self.assertTrue(all(entry.instate(['disabled']) for entry in window.locked))
        self.assertEqual(window.message.cget('state'), 'normal')
        self.assertTrue(window.apply_button.instate(['!disabled']))
        self.assertTrue(window.time_entries['pause'].instate(['!disabled']))
        kind, settings = window.controller.commands.get_nowait()
        self.assertEqual(kind, 'start')
        self.assertEqual(settings.message, 'Olá')

    def test_invalid_input_does_not_start(self):
        window = self.window()
        window.start()
        self.assertFalse(window.running)
        self.assertTrue(window.notice.get())
        self.assertTrue(window.controller.commands.empty())

    def test_new_day_clears_previous_details_from_visual_log(self):
        window = self.window()
        window.log_text.configure(state='normal')
        window.log_text.insert('end', 'Detalhes do dia anterior')
        window.log_text.configure(state='disabled')
        window.controller.events.put(('day', None))
        window._poll()
        self.assertEqual(window.log_text.get('1.0', 'end-1c'), '')

    def test_controls_remain_inside_window_at_common_scales(self):
        for scale in [1, 1.25, 1.5]:
            with self.subTest(scale=scale):
                window = self.window(scale)
                width, height = self.root.winfo_width(), self.root.winfo_height()
                for widget in [window.start_button, window.stop_button, window.apply_button, window.log_text]:
                    left = widget.winfo_rootx() - self.root.winfo_rootx()
                    top = widget.winfo_rooty() - self.root.winfo_rooty()
                    self.assertGreaterEqual(left, 0)
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(left + widget.winfo_width(), width)
                    self.assertLessEqual(top + widget.winfo_height(), height)
                self.destroy_root()

    def test_configuration_fits_minimum_size_without_scrolling_at_common_scales(self):
        for scale in [1, 1.25, 1.5]:
            with self.subTest(scale=scale):
                window = self.window(scale)
                self.root.geometry(f'{window.px(800)}x{window.px(640)}')
                self.root.update()
                self.assertFalse(hasattr(window, 'canvas'))
                for widget in [*window.locked, window.message, *window.time_entries.values(),
                               window.start_button, window.stop_button, window.apply_button]:
                    left = widget.winfo_rootx() - window.controls.winfo_rootx()
                    top = widget.winfo_rooty() - window.controls.winfo_rooty()
                    self.assertGreaterEqual(left, 0)
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(left + widget.winfo_width(), window.controls.winfo_width())
                    self.assertLessEqual(top + widget.winfo_height(), window.controls.winfo_height())
                self.destroy_root()

    def test_pause_minutes_are_loaded_and_included_in_settings(self):
        from twitch_storage import SettingsStore
        SettingsStore(Path(self.temporary.name) / 'config.json').save({'pause_seconds': 1800})
        window = self.window()
        self.assertEqual(window.variables['pause'].get(), '30')
        window.variables['client_id'].set('client')
        window.variables['channel'].set('canal')
        window.message.insert('1.0', 'Olá')
        window.variables['pause'].set('2,5')
        self.assertEqual(window._settings().pause, 150)

    def test_log_history_is_bounded_and_poll_leaves_events_for_next_frame(self):
        window = self.window()
        record = dict(timestamp=datetime.now().astimezone(), event='application',
                      data={'description': 'Evento de teste'})
        for _ in range(700):
            window._append_log(record)
        self.assertLessEqual(int(window.log_text.index('end-1c').split('.')[0]), 600)
        for _ in range(100):
            window.controller.events.put(('log', record))
        window._poll()
        self.assertFalse(window.controller.events.empty())

    def test_idle_poll_does_not_rewrite_unchanged_countdown(self):
        window = self.window()
        writes = []
        window.remaining.trace_add('write', lambda *args: writes.append(True))
        window._poll()
        window._poll()
        self.assertEqual(writes, [])

    def test_authorization_code_is_separate_from_log(self):
        window = self.window()
        window.controller.events.put(('authorization', ('https://www.twitch.tv/activate', 'SYNTHETIC_CODE')))
        window._poll()
        self.assertIn('SYNTHETIC_CODE', window.authorization.get())
        self.assertNotIn('SYNTHETIC_CODE', window.log_text.get('1.0', 'end'))
        window.controller.events.put(('authorization', None))
        window._poll()
        self.assertEqual(window.authorization.get(), '')

    def test_error_diagnostic_is_visible_with_stage_reason_and_source(self):
        window = self.window()
        record = dict(timestamp=datetime.now().astimezone(), event='error', data={
            'description': 'Twitch HTTP 400: token recusado. [Referência: abc123def456]',
            'diagnostic': dict(stage='Aguardando', exception_type='TwitchError',
                               reason_code='invalid_refresh_token',
                               frames=['twitch_chat.py:200 (request_json)']),
        })
        window.controller.events.put(('log', record))
        window._poll()
        text = window.log_text.get('1.0', 'end')
        for expected in ['abc123def456', 'Etapa: Aguardando', 'invalid_refresh_token', 'twitch_chat.py:200']:
            self.assertIn(expected, text)

    def test_old_error_log_without_diagnostic_still_displays(self):
        window = self.window()
        window._append_log(dict(timestamp=datetime.now().astimezone(), event='error',
                                data={'description': 'Twitch HTTP 400: Requisição recusada.'}))
        self.assertIn('Requisição recusada', window.log_text.get('1.0', 'end'))


if __name__ == '__main__':
    unittest.main()
