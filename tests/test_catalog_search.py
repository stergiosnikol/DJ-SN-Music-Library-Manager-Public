import sqlite3
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import dj_sn_manager_v3_24_1 as manager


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
        deadline = time.monotonic() + 3
        while self.app.disk_search_key is not None and self.app.disk_search_rows is None:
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
        old_token = self.app.disk_search_cancel
        self.assertEqual(self.search('no match'), ())
        self.app.search_results.put((old_token, {path: (path, 'old', str(self.other), '.mp3', 0)}, False))
        self.app.poll_search()
        self.assertEqual(self.app.tree.get_children(), ())
