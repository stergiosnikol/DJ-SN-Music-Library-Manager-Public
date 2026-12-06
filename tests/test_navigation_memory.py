import json
import sqlite3
import tempfile
import time
import tkinter as tk
import unittest
import wave
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import dj_sn_manager_v3_24_2 as manager


class NavigationMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.library = base / 'music'
        self.alpha = self.library / 'alpha'
        self.beta = self.library / 'beta'
        self.gamma = self.library / 'gamma'
        for folder in (self.alpha, self.beta, self.gamma):
            folder.mkdir(parents=True)
        self.db = base / 'catalog.sqlite3'
        self.settings = base / 'settings.json'
        self.settings.write_text(json.dumps({'music_library': str(self.library), 'other_setting': True}))
        self.memory = base / 'navigation_memory.json'
        self.start_app()
        self.addCleanup(self.close_app)

    def start_app(self):
        self.root = tk.Tk()
        with patch.object(manager, 'DB', self.db), patch.object(manager, 'SETTINGS', self.settings), patch.object(
            manager, 'DND_AVAILABLE', False
        ):
            self.app = manager.App(self.root)
        self.root.update()

    def close_app(self):
        if self.root is not None:
            for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
                self.root.after_cancel(callback)
            self.app.close()
            self.root = None

    def track(self, folder, name):
        path = folder / f'{name}.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            audio.writeframes(bytes(80 * 8000 * 2))
        return str(path)

    def select(self, path):
        self.app.tree.selection_set(path)
        self.app.tree.focus(path)
        self.root.update()

    def play(self, path):
        self.select(path)
        self.app.play_selected()

    def assert_folder(self, folder):
        self.assertEqual(self.app.folder.get(), str(folder))
        self.assertEqual(self.app.displayed_folder, str(folder))

    def test_browser_history_and_button_states(self):
        app = self.app
        self.assertTrue(app.back_button.instate(['disabled']))
        self.assertTrue(app.forward_button.instate(['disabled']))
        app.navigate(self.alpha)
        app.navigate(self.beta)
        self.assertTrue(app.back_button.instate(['!disabled']))
        self.assertTrue(app.forward_button.instate(['disabled']))
        app.back_button.invoke()
        self.assert_folder(self.alpha)
        self.assertTrue(app.forward_button.instate(['!disabled']))
        app.forward_button.invoke()
        self.assert_folder(self.beta)
        self.assertTrue(app.forward_button.instate(['disabled']))
        app.back()
        app.navigate(self.alpha)
        self.assertTrue(app.forward_button.instate(['!disabled']))
        app.navigate(self.gamma)
        self.assertTrue(app.forward_button.instate(['disabled']))
        app.back()
        app.back()
        self.assert_folder(self.library)
        self.assertTrue(app.back_button.instate(['disabled']))

    def test_up_home_and_browse_join_history(self):
        app = self.app
        app.navigate(self.alpha)
        app.up()
        self.assert_folder(self.library)
        app.back()
        self.assert_folder(self.alpha)
        app.home()
        self.assert_folder(self.library)
        app.browse()
        dialog = app._folder_browser
        self.assertTrue(dialog.winfo_exists())
        widgets = [widget for frame in dialog.winfo_children() for widget in frame.winfo_children()]
        listing = next(widget for widget in widgets if isinstance(widget, tk.Listbox))
        choose = next(widget for widget in widgets
                      if isinstance(widget, ttk.Button) and widget.cget('text') == 'Choose Folder')
        deadline = time.monotonic() + 2
        while choose.instate(['disabled']) and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertIn(self.beta.name, listing.get(0, tk.END))
        listing.selection_set(listing.get(0, tk.END).index(self.beta.name))
        choose.invoke()
        self.assert_folder(self.beta)
        app.back()
        self.assert_folder(self.library)

    def make_scrollable_folder(self):
        for index in range(120):
            (self.alpha / f'{index:03d}.wav').touch()
        self.app.navigate(self.alpha)
        self.root.update()
        selected = str(self.alpha / '100.wav')
        self.select(selected)
        self.app.tree.yview_moveto(0.35)
        self.root.update()
        return selected, self.app.tree.yview()[0]

    def test_selection_and_scroll_are_restored_independently_per_folder(self):
        selected, scroll = self.make_scrollable_folder()
        second = self.track(self.beta, 'track')
        self.app.navigate(self.beta)
        self.select(second)
        self.app.back()
        self.root.update()
        self.assertEqual(self.app.tree.selection(), (selected,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.app.forward()
        self.assertEqual(self.app.tree.selection(), (second,))
        self.assertEqual(self.app.tree.yview()[0], 0)
        self.assertIsNone(self.app.playing_path)

    def test_last_audio_selection_survives_selecting_subfolder(self):
        selected = self.track(self.library, 'track')
        self.app.refresh()
        self.select(selected)
        self.select(str(self.alpha))
        self.app.open_or_play()
        self.assert_folder(self.alpha)
        self.app.back()
        self.assertEqual(self.app.tree.selection(), (selected,))
        self.assertIsNone(self.app.playing_path)

    def test_reopening_restores_folder_track_and_scroll_without_playing(self):
        selected, scroll = self.make_scrollable_folder()
        self.close_app()
        self.start_app()
        self.assert_folder(self.alpha)
        self.assertEqual(self.app.tree.selection(), (selected,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.assertTrue(self.app.back_button.instate(['disabled']))
        self.assertIsNone(self.app.playing_path)

    def test_navigation_does_not_change_active_player_or_pause_state(self):
        first = self.track(self.alpha, 'first')
        second = self.track(self.beta, 'second')
        self.app.navigate(self.beta)
        self.select(second)
        self.app.navigate(self.alpha)
        self.play(first)
        player = self.app.native_player
        generation = self.app.play_generation
        playback_queue = self.app.play_queue[:]
        self.app._seek_to(25)
        self.app.back()
        self.assertEqual(self.app.tree.selection(), (second,))
        self.assertIs(self.app.native_player, player)
        self.assertTrue(player.isPlaying())
        self.assertGreaterEqual(self.app.current_position(), 25)
        self.app.pause_resume()
        self.app.forward()
        self.assertIs(self.app.native_player, player)
        self.assertTrue(self.app.paused)
        self.assertEqual(self.app.play_generation, generation)
        self.assertEqual(self.app.play_queue, playback_queue)

    def test_track_offsets_survive_switch_stop_and_reopen(self):
        first = self.track(self.alpha, 'first')
        second = self.track(self.alpha, 'second')
        self.app.navigate(self.alpha)
        self.play(first)
        self.app._seek_to(27)
        self.play(second)
        self.app._seek_to(42)
        self.app.stop()
        self.assertAlmostEqual(self.app.memory['positions'][first], 27, delta=0.3)
        self.assertAlmostEqual(self.app.memory['positions'][second], 42, delta=0.3)

        self.play(first)
        self.assertAlmostEqual(self.app.current_position(), 27, delta=0.4)
        self.app.pause_resume()
        self.app._seek_to(39)
        self.close_app()
        self.start_app()
        self.assertIsNone(self.app.playing_path)
        self.app.tree.focus_force()
        self.root.update()
        self.app.tree.event_generate('<KeyPress-space>')
        self.assertEqual(self.app.playing_path, first)
        self.assertTrue(self.app.native_player.isPlaying())
        self.assertAlmostEqual(self.app.current_position(), 39, delta=0.4)
        self.play(second)
        self.assertAlmostEqual(self.app.current_position(), 42, delta=0.4)

    def test_auto_next_uses_original_folder_and_starts_at_zero(self):
        first = self.track(self.alpha, 'first')
        missing = self.track(self.alpha, 'second')
        next_track = self.track(self.alpha, 'third')
        self.app.navigate(self.alpha)
        self.play(first)
        self.app._seek_to(20)
        self.app.memory['positions'].update({first: 18, next_track: 35})
        self.app.auto_next.set(True)
        self.app.navigate(self.beta)
        Path(missing).unlink()
        self.app.native_player.stop()
        self.app.check_player(self.app.play_generation)
        self.assert_folder(self.beta)
        self.assertEqual(self.app.playing_path, next_track)
        self.assertTrue(self.app.native_player.isPlaying())
        self.assertAlmostEqual(self.app.current_position(), 0, delta=0.3)
        self.assertNotIn(first, self.app.memory['positions'])
        self.app.auto_next.set(False)
        self.app.native_player.stop()
        self.app.check_player(self.app.play_generation)
        self.app.navigate(self.alpha)
        self.play(first)
        self.assertAlmostEqual(self.app.current_position(), 0, delta=0.3)

    def test_missing_folder_is_skipped_in_both_history_directions(self):
        self.app.navigate(self.alpha)
        self.app.navigate(self.beta)
        self.app.navigate(self.gamma)
        self.beta.rmdir()
        self.app.back()
        self.assert_folder(self.alpha)
        self.app.back()
        self.assert_folder(self.library)
        self.alpha.rmdir()
        self.app.forward()
        self.assert_folder(self.gamma)
        self.assertTrue(self.app.forward_button.instate(['disabled']))

    def test_renamed_track_and_disconnected_startup_folder_are_ignored(self):
        old = self.track(self.alpha, 'old')
        self.app.navigate(self.alpha)
        self.select(old)
        new = self.alpha / 'new.wav'
        Path(old).rename(new)
        self.app.home()
        self.app.back()
        self.assertEqual(self.app.tree.selection(), ())
        self.assertTrue(self.app.tree.exists(str(new)))
        self.assertIsNone(self.app.playing_path)
        self.close_app()
        self.alpha.rename(self.library / 'disconnected')
        self.start_app()
        self.assert_folder(self.library)
        self.assertIsNone(self.app.playing_path)

    def test_bad_bookmarks_are_ignored_without_discarding_legacy_data(self):
        track = self.track(self.alpha, 'track')
        self.close_app()
        self.memory.write_text(json.dumps({'last_folder': str(self.alpha), 'positions': {track: 999},
                                          'folders': {str(self.alpha): {'track': [], 'scroll': 'bad'}}}))
        settings = self.settings.read_bytes()
        with sqlite3.connect(self.db) as db:
            db.execute('INSERT INTO tracks VALUES (?, ?, ?, ?, ?)',
                       (track, 'track', str(self.alpha), '.wav', 1))
        self.start_app()
        self.assertEqual(self.app.tree.selection(), ())
        self.play(track)
        self.assertAlmostEqual(self.app.current_position(), 0, delta=0.3)
        self.close_app()
        self.assertEqual(self.settings.read_bytes(), settings)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT path, selected FROM tracks').fetchall(), [(track, 1)])

    def test_unreadable_memory_falls_back_to_empty_state(self):
        self.close_app()
        self.memory.write_text('{broken json')
        self.start_app()
        self.assert_folder(self.library)
        self.assertEqual(self.app.memory['positions'], {})
        self.assertIsNone(self.app.playing_path)

    def prepare_active_focus(self):
        manual, scroll = self.make_scrollable_folder()
        active = self.track(self.alpha, 'zzz-active')
        self.app.refresh()
        # Play from the library's folder before leaving it, then remember a
        # different selection and park the viewport well above the player row.
        self.play(active)
        self.app._seek_to(28)
        self.select(manual)
        self.app.tree.yview_moveto(scroll)
        self.root.update()
        return active, manual, scroll

    def assert_active_row_visible(self, track):
        self.root.update()
        self.assertEqual(self.app.tree.selection(), (track,))
        self.assertEqual(self.app.tree.focus(), track)
        self.assertTrue(self.app.tree.bbox(track))

    def test_back_reveals_playing_track_without_touching_player(self):
        active, manual, scroll = self.prepare_active_focus()
        self.app.navigate(self.beta)
        player = self.app.native_player
        generation = self.app.play_generation
        queue = self.app.play_queue[:]
        with patch.object(self.app, '_launch_player', wraps=self.app._launch_player) as launch, patch.object(
            self.app, '_seek_to', wraps=self.app._seek_to
        ) as seek, patch.object(self.app, 'pause_resume', wraps=self.app.pause_resume) as pause:
            self.app.back_button.invoke()
            self.assert_active_row_visible(active)
            launch.assert_not_called()
            seek.assert_not_called()
            pause.assert_not_called()
        self.assertIs(self.app.native_player, player)
        self.assertTrue(player.isPlaying())
        self.assertAlmostEqual(self.app.current_position(), 28, delta=0.8)
        self.assertEqual(self.app.play_generation, generation)
        self.assertEqual(self.app.play_queue, queue)
        self.assertGreater(self.app.tree.yview()[0], scroll)
        self.assertEqual(self.app.memory['folders'][str(self.alpha)]['track'], manual)

    def test_forward_reveals_paused_track_and_keeps_exact_position(self):
        active, _, scroll = self.prepare_active_focus()
        self.app.pause_resume()
        player = self.app.native_player
        position = self.app.current_position()
        generation = self.app.play_generation
        self.app.back()
        self.assert_folder(self.library)
        self.app.forward_button.invoke()
        self.assert_active_row_visible(active)
        self.assertGreater(self.app.tree.yview()[0], scroll)
        self.assertTrue(self.app.paused)
        self.assertIs(player, self.app.native_player)
        self.assertEqual(self.app.current_position(), position)
        self.assertEqual(self.app.play_generation, generation)

    def test_history_restores_view_when_only_the_filename_matches(self):
        for index in range(120):
            (self.beta / f'{index:03d}.wav').touch()
        duplicate = self.track(self.beta, 'zzz-active')
        remembered = str(self.beta / '080.wav')
        self.app.navigate(self.beta)
        self.select(remembered)
        self.app.tree.yview_moveto(0.45)
        scroll = self.app.tree.yview()[0]
        active, _, _ = self.prepare_active_focus()
        self.assertEqual(Path(duplicate).name, Path(active).name)
        self.app.back()
        self.assert_folder(self.beta)
        self.assertTrue(self.app.tree.exists(duplicate))
        self.assertEqual(self.app.tree.selection(), (remembered,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.assertEqual(self.app.playing_path, active)
        self.assertTrue(self.app.native_player.isPlaying())

    def test_automatic_focus_leaves_persistent_manual_view_intact(self):
        active, manual, scroll = self.prepare_active_focus()
        self.app.navigate(self.beta)
        self.app.back()
        self.assert_active_row_visible(active)
        self.close_app()
        self.start_app()
        self.assert_folder(self.alpha)
        self.assertEqual(self.app.tree.selection(), (manual,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.assertIsNone(self.app.playing_path)

    def test_direct_navigation_and_stopped_history_use_manual_view(self):
        active, manual, scroll = self.prepare_active_focus()
        self.app.navigate(self.beta)
        self.app.navigate(self.alpha)
        self.assertEqual(self.app.tree.selection(), (manual,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.assertEqual(self.app.playing_path, active)
        self.app.stop()
        self.app.back()
        self.app.forward()
        self.assertEqual(self.app.tree.selection(), (manual,))
        self.assertAlmostEqual(self.app.tree.yview()[0], scroll, delta=0.01)
        self.assertIsNone(self.app.playing_path)
