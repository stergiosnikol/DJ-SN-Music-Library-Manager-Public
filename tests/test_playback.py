import tempfile
import tkinter as tk
import unittest
import wave
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import dj_sn_manager_v3_24_1 as manager


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        library = Path(temporary.name)
        self.first = self.make_track(library / 'first.wav')
        self.second = self.make_track(library / 'second.wav')

        root = manager.TkinterDnD.Tk() if manager.DND_AVAILABLE else tk.Tk()
        self.root = root
        with patch.object(manager, 'DB', library / 'catalog.sqlite3'), patch.object(
            manager, 'load_library', return_value=str(library)
        ):
            self.app = manager.App(root)
        self.addCleanup(self.app.close)
        self.app.tree.selection_set(self.first)
        self.app.tree.focus(self.first)
        self.root.update()

    @staticmethod
    def make_track(path):
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            audio.writeframes(bytes(80 * 8000 * 2))
        return str(path)

    def press_space(self, widget):
        widget.focus_force()
        self.root.update()
        self.assertEqual(self.root.focus_get(), widget)
        widget.event_generate('<KeyPress-space>')
        widget.event_generate('<KeyRelease-space>')

    def point(self, event_type, fraction):
        timeline = self.app.timeline
        x = round((timeline.winfo_width() - 1) * fraction)
        y = timeline.winfo_height() // 2
        expected = min(self.app.track_duration, max(0, timeline.get(x, y)))
        timeline.event_generate(event_type, x=x, y=y)
        return expected

    def assert_timeline(self, target):
        self.assertAlmostEqual(self.app.current_position(), target, delta=0.25)
        self.assertAlmostEqual(self.app.timeline_value.get(), target, delta=0.25)
        elapsed = self.app.elapsed_label.get()
        self.assertIn(elapsed, (self.app._clock(target), self.app._clock(target + 0.25)))

    def test_click_updates_playing_track_before_mouse_release(self):
        self.app.play_selected()
        target = self.point('<ButtonPress-1>', 0.67)
        self.assert_timeline(target)
        self.assertTrue(self.app.native_player.isPlaying())
        self.point('<ButtonRelease-1>', 0.67)

    def test_click_updates_paused_track_and_preserves_pause(self):
        self.app.play_selected()
        self.app.pause_resume()
        target = self.point('<ButtonPress-1>', 0.35)
        self.assert_timeline(target)
        self.point('<ButtonRelease-1>', 0.35)
        self.app.check_player(self.app.play_generation)
        self.assert_timeline(target)
        self.assertTrue(self.app.paused)
        self.assertFalse(self.app.native_player.isPlaying())
        self.press_space(self.app.tree)
        self.assertTrue(self.app.native_player.isPlaying())
        self.assert_timeline(target)

    def test_drag_preview_survives_automatic_update_and_commits_on_release(self):
        self.app.play_selected()
        start = self.point('<ButtonPress-1>', 0.25)
        target = self.point('<B1-Motion>', 0.8)
        self.app.check_player(self.app.play_generation)
        self.assertAlmostEqual(self.app.timeline_value.get(), target)
        self.assertEqual(self.app.elapsed_label.get(), self.app._clock(target))
        self.assertAlmostEqual(self.app.current_position(), start, delta=0.25)
        self.point('<ButtonRelease-1>', 0.8)
        self.assert_timeline(target)

    def test_old_drag_cannot_seek_a_replacement_track(self):
        self.app.play_selected()
        self.point('<ButtonPress-1>', 0.25)
        self.point('<B1-Motion>', 0.8)
        self.app.tree.selection_set(self.second)
        self.app.play_selected()
        self.point('<ButtonRelease-1>', 0.8)
        self.assertEqual(self.app.playing_path, self.second)
        self.assert_timeline(0)

    def test_one_space_plays_then_pauses_and_resumes(self):
        self.press_space(self.app.tree)
        self.assertEqual(self.app.playing_path, self.first)
        self.assertTrue(self.app.native_player.isPlaying())
        self.assertEqual(self.app.tree.selection(), (self.first,))
        self.press_space(self.app.tree)
        self.assertTrue(self.app.paused)
        self.assertFalse(self.app.native_player.isPlaying())
        self.press_space(self.app.tree)
        self.assertFalse(self.app.paused)
        self.assertTrue(self.app.native_player.isPlaying())

    def test_one_space_starts_new_selection_while_playing_or_paused(self):
        self.app.play_selected()
        self.app.tree.selection_set(self.second)
        self.app.tree.focus(self.second)
        self.press_space(self.app.tree)
        self.assertEqual(self.app.playing_path, self.second)
        self.assertTrue(self.app.native_player.isPlaying())
        self.app.pause_resume()
        self.app.tree.selection_set(self.first)
        self.app.tree.focus(self.first)
        self.press_space(self.app.tree)
        self.assertEqual(self.app.playing_path, self.first)
        self.assertTrue(self.app.native_player.isPlaying())

    def test_space_fires_once_when_a_playback_button_has_focus(self):
        buttons = self.app.timeline.master.master.winfo_children()
        play = next(
            widget
            for frame in buttons
            for widget in frame.winfo_children()
            if isinstance(widget, ttk.Button) and widget.cget('text') == '▶ Play selected'
        )
        self.app.play_selected()
        player = self.app.native_player
        self.press_space(play)
        self.assertIs(self.app.native_player, player)
        self.assertTrue(self.app.paused)

    def test_space_restarts_a_track_that_ended_before_the_poll(self):
        self.app.play_selected()
        finished = self.app.native_player
        finished.stop()
        self.press_space(self.app.tree)
        self.assertIsNot(self.app.native_player, finished)
        self.assertTrue(self.app.native_player.isPlaying())

    def test_search_and_other_text_fields_accept_spaces(self):
        search = next(
            widget
            for frame in self.root.winfo_children()
            for widget in frame.winfo_children()
            if isinstance(widget, ttk.Entry) and str(widget.cget('textvariable')) == str(self.app.query)
        )
        self.press_space(search)
        self.assertEqual(search.get(), ' ')
        self.assertIsNone(self.app.playing_path)
        dialog = tk.Toplevel(self.root)
        text = tk.Text(dialog)
        text.pack()
        self.press_space(text)
        self.assertEqual(text.get('1.0', 'end-1c'), ' ')
        self.assertIsNone(self.app.playing_path)
