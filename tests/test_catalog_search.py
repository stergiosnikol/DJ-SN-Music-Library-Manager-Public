import sqlite3
import tempfile
import threading
import unicodedata
import wave
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import dj_sn_manager_v3_24_2 as manager


class CatalogSearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.library = base / 'music'
        self.indexed_folder = self.library / 'Indexed'
        self.other = self.library / 'Unindexed'
        self.sibling = base / 'music-extra'
        for folder in (self.indexed_folder, self.other, self.sibling):
            folder.mkdir(parents=True)
        self.db = base / 'catalog.sqlite3'
        self.root = tk.Tk()
        with patch.object(manager, 'DB', self.db), patch.object(
            manager, 'load_library', return_value=str(self.library)
        ), patch.object(manager, 'DND_AVAILABLE', False):
            self.app = manager.App(self.root)
        self.addCleanup(self.close_app)
        self.root.update()

    def close_app(self):
        for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
            self.root.after_cancel(callback)
        self.app.close()

    def create_track(self, folder, name):
        path = folder / name
        path.touch()
        return str(path)

    def index(self, path, selected=0):
        p = Path(path)
        self.app.db.execute('INSERT INTO tracks VALUES (?, ?, ?, ?, ?)',
                            (path, p.stem, str(p.parent), p.suffix.lower(), selected))
        self.app.db.commit()

    def search(self, term='chi mai', scope='all'):
        self.app.scope.set(scope)
        self.app.query.set(term)
        self.app.search()
        return self.wait_for_search()

    def wait_for_search(self):
        deadline = time.monotonic() + 3
        while not self.app.search_complete:
            self.assertLess(time.monotonic(), deadline, 'On-disk search did not finish')
            self.root.update()
            time.sleep(0.01)
        return self.app.tree.get_children()

    def test_entire_library_finds_unindexed_audio_and_deduplicates_indexed_rows(self):
        indexed = self.create_track(self.indexed_folder, 'Track - CHI MAI.mp3')
        unindexed = self.create_track(self.other, 'Chi Mai-Ennio Morricone.MP3')
        self.create_track(self.other, '._Chi Mai-Ennio Morricone.MP3')
        self.create_track(self.other, 'Chi Mai.txt')
        self.create_track(self.sibling, 'Chi Mai.wav')
        hidden = self.library / '.hidden'
        hidden.mkdir()
        self.create_track(hidden, 'Chi Mai.wav')
        self.index(indexed, selected=1)
        self.assertEqual(set(self.search()), {indexed, unindexed})
        self.assertEqual(self.app.tree.set(indexed, 'playlist'), 'YES')
        self.assertEqual(set(self.search('CHI MAI')), {indexed, unindexed})
        with sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True) as db:
            self.assertEqual(db.execute('SELECT path, selected FROM tracks').fetchall(), [(indexed, 1)])

    def test_current_folder_limits_results_to_subtree(self):
        inside = self.create_track(self.indexed_folder, 'Chi Mai.mp3')
        nested = self.indexed_folder / 'Nested'
        nested.mkdir()
        descendant = self.create_track(nested, 'Chi Mai.mp3')
        self.create_track(self.other, 'Chi Mai.mp3')
        sibling = self.library / 'Indexed extra'
        sibling.mkdir()
        outside = self.create_track(sibling, 'Chi Mai.mp3')
        self.index(outside)
        self.app.navigate(self.indexed_folder)
        self.assertEqual(set(self.search(scope='folder')), {inside, descendant})
        self.app.navigate(self.sibling)
        self.assertEqual(self.search(scope='folder'), ())

    def test_unavailable_library_still_returns_indexed_results(self):
        path = self.create_track(self.indexed_folder, 'Chi Mai.mp3')
        self.index(path)
        self.library.rename(self.library.with_name('offline'))
        self.assertEqual(self.search(), (path,))
        self.assertIn('Some folders were unavailable', self.app.status.get())

    def test_new_request_ignores_stale_background_results(self):
        path = self.create_track(self.other, 'Chi Mai.mp3')
        self.assertEqual(self.search(), (path,))
        old_token = self.app.search_cancel
        self.assertEqual(self.search('no match'), ())
        self.app.search_results.put((old_token, None, True))
        self.app.poll_search()
        self.assertEqual(self.app.tree.get_children(), ())

    def test_requested_english_queries_return_equivalent_path_sets(self):
        chi = {self.create_track(folder, 'Chi Mai.mp3') for folder in (self.indexed_folder, self.other)}
        survive = {self.create_track(folder, 'I Will Survive.flac') for folder in (self.indexed_folder, self.other)}
        for path in chi | survive:
            if Path(path).parent == self.indexed_folder:
                self.index(path)
        for term in ('Chi Mai', 'chi mai', 'CHI MAI', 'cHi MaI'):
            with self.subTest(term=term):
                self.assertEqual(set(self.search(term)), chi)
        for term in ('i will survive', 'I WILL SURVIVE'):
            with self.subTest(term=term):
                self.assertEqual(set(self.search(term)), survive)

    def test_greek_case_accents_and_unicode_composition_match_both_sources(self):
        name = 'Ένα Τραγούδι στο Φώς'
        indexed = self.create_track(self.indexed_folder, name + '.wav')
        disk = self.create_track(self.other, unicodedata.normalize('NFD', name) + '.mp3')
        self.index(indexed)
        for term in (name, name.lower(), name.upper(), 'ενα τραγουδι στο φως',
                     unicodedata.normalize('NFD', name.lower())):
            with self.subTest(term=term):
                self.assertEqual(set(self.search(term)), {indexed, disk})

    def test_latin_accents_partial_filenames_and_extensions(self):
        indexed = self.create_track(self.indexed_folder, '01 Beyoncé - Déjà Vu.MP3')
        disk = self.create_track(self.other, '02 BEYONCE — DEJA VU.mp3')
        wrong_extension = self.create_track(self.other, '03 Beyonce - Deja Vu.flac')
        self.index(indexed)
        for term in ('deja vu.mp3', 'DÉJÀ VU.MP3', 'déjà vu.m'):
            self.assertEqual(set(self.search(term)), {indexed, disk})
        self.assertEqual(set(self.search('beyonce')), {indexed, disk, wrong_extension})
        self.assertEqual(set(self.search('deja vu')), {indexed, disk, wrong_extension})

    def test_enter_runs_find_and_normalizes_query_and_filename_whitespace(self):
        path = self.create_track(self.other, 'I  Will\tSurvive.mp3')
        self.app.scope.set('all')
        entry = next(widget for frame in self.root.winfo_children() for widget in frame.winfo_children()
                     if isinstance(widget, ttk.Entry) and str(widget.cget('textvariable')) == str(self.app.query))
        entry.focus_force()
        self.root.update()
        self.app.query.set('  I\tWILL\u00a0  SURVIVE  ')
        entry.event_generate('<Return>')
        self.assertIsNotNone(self.app.search_key)
        self.assertEqual(self.wait_for_search(), (path,))

    def test_status_distinguishes_stored_rows_from_indexed_library_tracks(self):
        track = self.create_track(self.indexed_folder, 'Chi Mai.mp3')
        sidecar = self.create_track(self.indexed_folder, '._Chi Mai.mp3')
        elsewhere = self.create_track(self.sibling, 'Chi Mai.mp3')
        for path in (track, sidecar, elsewhere):
            self.index(path)
        self.assertEqual(self.search(), (track,))
        self.assertIn('Indexed: 1 in library / 3 stored', self.app.status.get())

    def test_background_catalog_and_disk_search_do_not_block_tk_or_autoplay(self):
        tracks = []
        for name in ('first.wav', 'second.wav'):
            path = self.indexed_folder / name
            with wave.open(str(path), 'wb') as audio:
                audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                audio.writeframes(bytes(80 * 8000 * 2))
            tracks.append(str(path))
        self.app.navigate(self.indexed_folder)
        self.app.tree.selection_set(tracks[0])
        self.app.play_selected()
        self.app.auto_next.set(True)
        player = self.app.native_player
        generation = self.app.play_generation
        queue = self.app.play_queue[:]
        entered = threading.Event()
        release = threading.Event()
        callback = threading.Event()
        original = manager.load_indexed_search

        def delayed(*args):
            entered.set()
            release.wait(2)
            return original(*args)

        with patch.object(manager, 'load_indexed_search', side_effect=delayed):
            try:
                self.app.scope.set('all')
                self.app.query.set('first')
                self.app.search()
                self.assertTrue(entered.wait(0.5))
                self.root.after(0, callback.set)
                self.root.update()
                self.assertTrue(callback.is_set())
                self.assertFalse(self.app.search_complete)
                self.assertIs(self.app.native_player, player)
                self.assertTrue(player.isPlaying())
                self.assertEqual(self.app.play_generation, generation)
                self.assertEqual(self.app.play_queue, queue)
                player.stop()
                self.app.check_player(generation)
                self.assertEqual(self.app.playing_path, tracks[1])
                self.assertTrue(self.app.native_player.isPlaying())
            finally:
                release.set()
            self.assertEqual(self.wait_for_search(), (tracks[0],))
        self.assertEqual(self.app.playing_path, tracks[1])
        self.assertTrue(self.app.native_player.isPlaying())

    def test_new_query_cancels_a_worker_in_progress(self):
        first = self.create_track(self.other, 'Chi Mai.mp3')
        second = self.create_track(self.other, 'I Will Survive.mp3')
        original = manager.find_audio_on_disk
        entered = threading.Event()
        release = threading.Event()
        cancelled = threading.Event()

        def delayed(base, matches, is_cancelled, onerror):
            if matches('Chi Mai'):
                entered.set()
                release.wait(2)
                if is_cancelled():
                    cancelled.set()
                return {first: (first, 'Chi Mai', str(self.other), '.mp3', 0)}
            return original(base, matches, is_cancelled, onerror)

        with patch.object(manager, 'find_audio_on_disk', side_effect=delayed):
            try:
                self.app.scope.set('all')
                self.app.query.set('Chi Mai')
                self.app.search()
                self.assertTrue(entered.wait(0.5))
                self.assertEqual(self.search('I Will Survive'), (second,))
            finally:
                release.set()
            self.assertTrue(cancelled.wait(0.5))
            self.root.update()
        self.assertEqual(self.app.tree.get_children(), (second,))
