#!/usr/bin/env python3
"""DJ_SN Music Library Manager — read-only catalog and playlist builder."""
import csv
import fnmatch
import shutil
import uuid
import threading
import queue
import os
import re
import tempfile
import unicodedata
import zipfile
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit
import sqlite3
import json
import subprocess
import signal
import time
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

# Tk's built-in Treeview cannot initiate native macOS file drags.
# tkinterdnd2 supplies TkDND's native drag source support when installed.
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES, COPY
    DND_AVAILABLE = True
except ImportError:
    TkinterDnD = None
    DND_FILES = COPY = None
    DND_AVAILABLE = False

# Native macOS audio engine with accurate time seeking (requires PyObjC).
try:
    from Foundation import NSURL
    from AVFoundation import AVAudioPlayer
    AV_AUDIO_AVAILABLE = True
except ImportError:
    NSURL = AVAudioPlayer = None
    AV_AUDIO_AVAILABLE = False

EXTS = {'.mp3', '.wav', '.aiff', '.aif', '.flac', '.m4a', '.aac', '.ogg'}
DB = Path.home() / 'DJ_SN_Music_Library_Manager_v320' / 'catalog.sqlite3'

SETTINGS = DB.parent / 'settings.json'


def load_library():
    try:
        data = json.loads(SETTINGS.read_text(encoding='utf-8'))
        value = data.get('music_library')
        if isinstance(value, str) and value and Path(value).is_absolute():
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return str(Path.home() / 'Music')


def load_navigation_memory(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        'last_folder': data.get('last_folder'),
        'folders': data['folders'] if isinstance(data.get('folders'), dict) else {},
        'positions': data['positions'] if isinstance(data.get('positions'), dict) else {},
    }


def visible_audio_batches(base, onerror=None):
    """Yield the same visible audio files for indexing and on-disk searches."""
    for folder, dirs, names in os.walk(base, onerror=onerror):
        dirs[:] = [name for name in dirs if not name.startswith('.')
                   and name.casefold() not in ('$recycle.bin', 'system volume information')]
        yield [path for name in names if not name.startswith('.')
               and (path := Path(folder, name)).suffix.lower() in EXTS]


def folder_filter(folder):
    folder = os.path.abspath(os.path.expanduser(folder))
    prefix = folder.rstrip('/') + '/'
    return '(folder = ? OR substr(folder, 1, ?) = ?)', (folder, len(prefix), prefix)


def search_base(library, folder=None):
    library = os.path.abspath(os.path.expanduser(library))
    if folder is not None:
        folder = os.path.abspath(os.path.expanduser(folder))
        shared = os.path.commonpath((library, folder))
        if shared == library:
            library = folder
        elif shared != folder:
            return None
    if library in ('/', '/Volumes', str(Path.home())):
        return None
    if any(part.startswith('.') or part.casefold() in ('$recycle.bin', 'system volume information')
           for part in Path(library).parts):
        return None
    return library


def search_text(value):
    if value.isascii():
        return ' '.join(value.lower().split())
    decomposed = unicodedata.normalize('NFKD', value)
    unaccented = ''.join(char for char in decomposed if not unicodedata.category(char).startswith('M'))
    return ' '.join(unaccented.casefold().split())


def search_matcher(term):
    pattern = re.sub(r'%+', '%', search_text(term))
    if '%' not in pattern and '_' not in pattern:
        def matches(value):
            return pattern in search_text(value)
        return matches
    # Keep the existing SQLite LIKE wildcard behavior for % and _.
    wildcard_chars = {'%': '*', '_': '?', '[': '[[]', '*': '[*]', '?': '[?]'}
    glob = ''.join(wildcard_chars.get(char, char) for char in pattern)
    wildcard = re.compile(fnmatch.translate('*' + glob + '*'))
    return lambda value: wildcard.match(search_text(value)) is not None


def find_audio_on_disk(base, matches, cancelled, onerror):
    results = {}
    for batch in visible_audio_batches(base, onerror):
        if cancelled():
            break
        if not batch:
            continue
        folder = str(batch[0].parent)
        folder_matches = matches(folder)
        for path in batch:
            if cancelled():
                return results
            if (folder_matches or matches(path.name)) and os.path.isfile(path):
                results[str(path)] = (str(path), path.stem, folder, path.suffix.lower(), 0)
    return results


def library_filter(root):
    condition, args = folder_filter(root)
    return (
        condition + " AND instr(path, '/.') = 0 "
        "AND instr(lower(path), '/$recycle.bin/') = 0 "
        "AND instr(lower(path), '/system volume information/') = 0",
        args
    )


@dataclass
class SearchResult:
    rows: list
    matches: int
    indexed: int
    stored: int
    playlist: int
    status: str = ''


def search_result(rows, indexed, stored, playlist, status=''):
    visible = sorted(rows.values(), key=lambda row: (row[1].casefold(), row[0]))[:2000]
    return SearchResult(visible, len(rows), indexed, stored, playlist, status)


def load_indexed_search(database, library, folder, matches, cancelled):
    with closing(sqlite3.connect(database.absolute().as_uri() + '?mode=ro', uri=True)) as db:
        db.set_progress_handler(lambda: int(cancelled()), 1000)
        db.create_function('search_match', 1, lambda value: int(bool(matches(value or ''))))
        db.create_function('search_filename', 1, os.path.basename)
        condition, args = library_filter(library)
        indexed, playlist = db.execute(
            'SELECT COUNT(*), COUNT(CASE WHEN selected=1 THEN 1 END) FROM tracks WHERE ' + condition,
            args).fetchone()
        stored = db.execute('SELECT COUNT(*) FROM tracks').fetchone()[0]
        if folder is not None:
            folder_condition, folder_args = folder_filter(folder)
            condition += ' AND ' + folder_condition
            args += folder_args
        rows = db.execute(
            'SELECT path,title,folder,ext,selected FROM tracks WHERE ' + condition
            + ' AND (search_match(title) OR search_match(folder) OR search_match(search_filename(path)))',
            args)
        return {row[0]: row for row in rows}, indexed, stored, playlist


def _path_key(value):
    return unicodedata.normalize('NFC', value).casefold()


def read_zip_playlist(path):
    entries = []
    info = None
    with path.open(encoding='utf-8-sig') as playlist:
        for raw in playlist:
            line = raw.rstrip('\r\n')
            if not line.strip():
                continue
            if line.startswith('#EXT-X-'):
                raise ValueError('HLS streaming playlists cannot be packaged.')
            if line.startswith('#EXTINF:'):
                info = line
            elif not line.startswith('#'):
                entries.append((line, info))
                info = None
    return entries


def _reference_paths(reference):
    if re.match(r'^[a-z][a-z0-9+.-]*:', reference, re.IGNORECASE) and not re.match(r'^[a-z]:[\\/]', reference, re.IGNORECASE):
        try:
            url = urlsplit(reference)
            if url.scheme.lower() != 'file' or url.netloc not in ('', 'localhost'):
                return ()
            return (unquote(url.path),)
        except ValueError:
            return ()
    path = reference.replace('\\', '/')
    return tuple(dict.fromkeys((path, unquote(path))))


def _audio_source(path):
    if path.suffix.lower() not in EXTS:
        return None
    try:
        file = path.resolve(strict=True)
        if file.is_file():
            return file
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _find_on_drives(variants, drive_index):
    for variant in variants:
        parts = [_path_key(part) for part in variant.split('/') if part not in ('', '.', '..')]
        if not parts:
            continue
        matches = {}
        for candidate in drive_index.get(parts[-1], ()):
            candidate_parts = (_path_key(part) for part in reversed(candidate.parts))
            score = 0
            for expected, actual in zip(reversed(parts), candidate_parts):
                if expected != actual:
                    break
                score += 1
            matches[candidate] = score
        if matches:
            best = max(matches.values())
            closest = [path for path, score in matches.items() if score == best]
            if len(closest) == 1:
                return _audio_source(closest[0]), None
            return None, f'{len(closest)} equally matching files on mounted drives'
    return None, None


def locate_zip_audio(entries, base, volumes, progress):
    resolved = []
    pending = {}
    cache = {}
    for number, (reference, _) in enumerate(entries, 1):
        if reference not in cache:
            variants = _reference_paths(reference)
            source = next((file for variant in variants
                           if not re.match(r'^[a-z]:/', variant, re.IGNORECASE)
                           if (file := _audio_source(base / Path(variant).expanduser()))), None)
            cache[reference] = source, variants
            if source is None and variants:
                pending[reference] = variants
        if number % 250 == 0:
            progress(f'Checking playlist entries: {number:,} / {len(entries):,}')

    drive_index = {}
    if pending:
        names = {_path_key(Path(variant).name) for variants in pending.values() for variant in variants}
        for volume in volumes:
            progress(f'Looking for audio on {volume.name}…')
            for directory, folders, files in os.walk(volume, followlinks=False):
                folders[:] = [name for name in folders if not name.startswith('.')
                              and name not in ('$RECYCLE.BIN', 'System Volume Information')]
                for name in files:
                    key = _path_key(name)
                    if key in names:
                        drive_index.setdefault(key, []).append(Path(directory) / name)

    fallback = {reference: _find_on_drives(variants, drive_index)
                for reference, variants in pending.items()}
    missing = []
    for number, (reference, info) in enumerate(entries, 1):
        source, variants = cache[reference]
        reason = None
        if source is None and variants:
            source, reason = fallback[reference]
        if source is None:
            missing.append((number, reference, reason or 'File unavailable or unsupported'))
        resolved.append((source, info))
    return resolved, missing


@dataclass(frozen=True)
class ZipAudio:
    source: Path
    member: str
    size: int
    modified_ns: int


def plan_playlist_zip(entries, base, volumes=(), progress=lambda _: None):
    if not entries:
        raise ValueError('The playlist has no audio entries.')
    resolved, missing = locate_zip_audio(entries, base, volumes, progress)
    audio = {}
    unreadable = {}
    used_names = set()
    lines = ['#EXTM3U']
    for number, (source, info) in enumerate(resolved, 1):
        if source is None:
            continue
        if source not in audio and source not in unreadable:
            try:
                with source.open('rb') as file:
                    stat = os.fstat(file.fileno())
            except OSError as exc:
                unreadable[source] = f'Cannot read audio: {exc.strerror or exc}'
            else:
                name = unicodedata.normalize('NFC', source.name)
                name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name)
                stem, extension = os.path.splitext(name)
                candidate = name
                suffix = 2
                while _path_key(candidate) in used_names:
                    candidate = f'{stem} ({suffix}){extension}'
                    suffix += 1
                used_names.add(_path_key(candidate))
                audio[source] = ZipAudio(source, f'Music/{candidate}', stat.st_size, stat.st_mtime_ns)
        if source in unreadable:
            missing.append((number, entries[number - 1][0], unreadable[source]))
            continue
        if info:
            lines.append(info)
        lines.append(audio[source].member)
    manifest = ('\n'.join(lines) + '\n').encode('utf-8')
    return list(audio.values()), manifest, sorted(missing)


def _zip_size(audio, manifest):
    # Stored audio plus space for local and central headers and ZIP64 records.
    members = ['Playlist.m3u8', *(item.member for item in audio)]
    return sum(item.size for item in audio) + len(manifest) + 256 + sum(
        160 + 2 * len(name.encode('utf-8')) for name in members)


def _format_zip_size(size):
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if size < 1024 or unit == 'TiB':
            return f'{size:,.1f} {unit}'
        size /= 1024


def write_playlist_zip(folder, name, audio, manifest, progress=lambda *_: None):
    estimate = _zip_size(audio, manifest)
    if shutil.disk_usage(folder).free < estimate:
        raise OSError(f'The destination needs approximately {_format_zip_size(estimate)} of free space.')

    with tempfile.NamedTemporaryFile(dir=folder, prefix='.dj-sn-', suffix='.tmp', delete=False) as file:
        temporary = Path(file.name)
    copied = 0
    total = sum(item.size for item in audio)
    notified_at = 0.0
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_STORED) as archive:
            archive.writestr('Playlist.m3u8', manifest)
            for number, item in enumerate(audio, 1):
                with item.source.open('rb') as source:
                    def check_source():
                        stat = os.fstat(source.fileno())
                        if (stat.st_size, stat.st_mtime_ns) != (item.size, item.modified_ns):
                            raise OSError(f'Audio changed during export: {item.source}')

                    check_source()
                    member = zipfile.ZipInfo(item.member)
                    member.file_size = item.size
                    with archive.open(member, 'w', force_zip64=item.size >= zipfile.ZIP64_LIMIT) as output:
                        remaining = item.size
                        while remaining:
                            chunk = source.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise OSError(f'Audio became incomplete: {item.source}')
                            output.write(chunk)
                            copied += len(chunk)
                            remaining -= len(chunk)
                            now = time.monotonic()
                            if now - notified_at >= 0.15:
                                progress(copied, total, number, len(audio))
                                notified_at = now
                    check_source()
            progress(total, total, len(audio), len(audio))

        size = temporary.stat().st_size
        target = folder / f'{name}.zip'
        suffix = 2
        while True:
            try:
                with target.open('xb'):
                    pass
                break
            except FileExistsError:
                target = folder / f'{name} ({suffix}).zip'
                suffix += 1
        try:
            os.replace(temporary, target)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return target, size
    finally:
        temporary.unlink(missing_ok=True)



class App:
    def __init__(self, root):
        self.root = root
        root.title('DJ_SN Music Library Manager v3.24.2 — Standalone macOS Beta')
        root.geometry('1100x680')
        DB.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DB)
        self.db.execute('CREATE TABLE IF NOT EXISTS tracks (path TEXT PRIMARY KEY, title TEXT, folder TEXT, ext TEXT, selected INTEGER DEFAULT 0)')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_title ON tracks(title)')
        self.db.commit()
        self.player = None
        self.native_player = None
        self.paused = False
        self.playing_path = None
        self.position = 0.0
        self.started_at = None
        self.play_generation = 0
        self.now_playing = tk.StringVar(value='No track playing')
        self.timeline_value = tk.DoubleVar(value=0.0)
        self.elapsed_label = tk.StringVar(value='00:00')
        self.duration_label = tk.StringVar(value='00:00')
        self.track_duration = 0.0
        self.dragging_timeline = False
        self.timeline_drag_target = None
        self.auto_next = tk.BooleanVar(value=False)
        self.play_queue = []
        self.library_root = load_library()
        self.memory_path = DB.with_name('navigation_memory.json')
        self.memory = load_navigation_memory(self.memory_path)
        last_folder = self.memory['last_folder']
        self.current_folder = (last_folder if isinstance(last_folder, str) and os.path.isabs(last_folder)
                               and os.path.isdir(last_folder)
                               else self.library_root)
        self.folder = tk.StringVar(value=self.current_folder)
        self.back_history = []
        self.forward_history = []
        self.displayed_folder = None
        self.history_focus = None
        self.browser_mode = True  # Show real disk folders, like Finder
        self.scan_queue = queue.Queue()
        self.search_database = DB
        self.search_results = queue.Queue()
        self.search_key = None
        self.search_cancel = threading.Event()
        self.search_result = None
        self.search_complete = True
        self.copy_queue = queue.Queue()
        self.copying = False
        self.scanning = False
        self.query = tk.StringVar()
        self.scope = tk.StringVar(value='folder')
        top = ttk.Frame(root, padding=12); top.pack(fill='x')
        ttk.Label(top, text='Music folder:').pack(side='left')
        folder_entry = ttk.Entry(top, textvariable=self.folder, width=35)
        folder_entry.pack(side='left', padx=6)
        folder_entry.bind('<Return>', lambda event: self.navigate(self.folder.get()))
        self.back_button = ttk.Button(top, text='Back', command=self.back, state='disabled')
        self.back_button.pack(side='left', padx=2)
        self.forward_button = ttk.Button(top, text='Forward', command=self.forward, state='disabled')
        self.forward_button.pack(side='left', padx=2)
        ttk.Button(top, text='Up', command=self.up).pack(side='left', padx=2)
        ttk.Button(top, text='Home', command=self.home).pack(side='left', padx=2)
        ttk.Button(top, text='Browse', command=self.browse).pack(side='left', padx=2)
        librarybar = ttk.Frame(root, padding=(12, 0, 12, 8))
        librarybar.pack(fill='x')
        ttk.Button(librarybar, text='Set Music Library',
                   command=self.set_music_library).pack(side='left', padx=2)
        self.scan_button = ttk.Button(librarybar, text='Scan / Refresh folder', command=self.scan)
        self.scan_button.pack(side='left', padx=4)
        search = ttk.Frame(root, padding=(12, 0, 12, 10)); search.pack(fill='x')
        ttk.Label(search, text='Search:').pack(side='left')
        entry = ttk.Entry(search, textvariable=self.query, width=30); entry.pack(side='left', padx=6)
        entry.bind('<Return>', self.search)
        ttk.Button(search, text='Find', command=self.search).pack(side='left')
        ttk.Button(search, text='Show all', command=self.show_all).pack(side='left', padx=3)
        ttk.Button(search, text='Show folder tracks', command=self.show_folder_tracks).pack(side='left', padx=3)
        ttk.Radiobutton(search, text='Current folder', variable=self.scope, value='folder', command=self.show_folder_tracks).pack(side='left', padx=3)
        ttk.Radiobutton(search, text='Entire library', variable=self.scope, value='all', command=self.refresh).pack(side='left', padx=3)
        playlistbar = ttk.Frame(root, padding=(12, 0, 12, 8))
        playlistbar.pack(fill='x')
        ttk.Button(playlistbar, text='Add to Playlist', command=self.select).pack(side='left', padx=8)
        ttk.Button(playlistbar, text='Export Playlist CSV', command=self.export).pack(side='left')
        exports = ttk.Frame(root, padding=(12, 0, 12, 8)); exports.pack(fill='x')
        ttk.Button(exports, text='Export Full Library CSV', command=self.export_full).pack(side='left', padx=(0, 8))
        ttk.Button(exports, text='Export Folder Structure CSV', command=self.export_folders).pack(side='left', padx=(0, 8))
        ttk.Button(exports, text='Show in Finder', command=self.show_in_finder).pack(side='left', padx=(0, 8))
        ttk.Button(exports, text='Export Rekordbox Playlist (M3U8)', command=self.export_m3u8).pack(side='left')
        self.zip_exporting = False
        self.zip_button = ttk.Button(exports, text='Export Playlist + Audio (ZIP)',
                                     command=self.export_playlist_zip)
        self.zip_button.pack(side='left', padx=8)
        trackbar = ttk.Frame(root, padding=(12, 0, 12, 8)); trackbar.pack(fill='x')
        ttk.Button(trackbar, text='Export Current Folder CSV', command=lambda: self.export_tracks('current')).pack(side='left', padx=4)
        ttk.Button(trackbar, text='Export Selected Folders / Tracks CSV', command=lambda: self.export_tracks('selected')).pack(side='left', padx=4)
        ttk.Button(trackbar, text='Export Selected / Folder M3U8', command=lambda: self.export_tracks('selected', True)).pack(side='left', padx=4)
        ttk.Button(trackbar, text='Export All Disk Tracks CSV', command=lambda: self.export_tracks('all')).pack(side='left', padx=4)
        cloudbar = ttk.Frame(root, padding=(12, 0, 12, 6)); cloudbar.pack(fill='x')
        self.copy_button = ttk.Button(cloudbar, text='Copy Selected Folders to iCloud Drive', command=self.copy_folders_to_icloud)
        self.copy_button.pack(side='left')
        ttk.Label(cloudbar, text='Select folders with Cmd/Shift; original files remain unchanged').pack(side='left', padx=12)
        ttk.Button(cloudbar, text='Reveal for Apple Music Drag', command=self.reveal_for_music).pack(side='left', padx=8)
        frame = ttk.Frame(root, padding=(12,0,12,8)); frame.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(frame, columns=('title','folder','ext','playlist','path'), show='headings', selectmode='extended')
        for col, width in [('title',260),('folder',230),('ext',65),('playlist',70),('path',450)]:
            self.tree.heading(col, text=col.title()); self.tree.column(col, width=width)
        vs = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side='left', fill='both', expand=True); vs.pack(side='right', fill='y')
        self.tree.bind('<Double-1>', self.open_or_play)
        self.tree.bind('<<TreeviewSelect>>', self._remember_track_selection)
        self.tree.bind('<ButtonRelease-1>', lambda event: self.tree.focus_set(), add='+')
        self.root.bind_all('<Left>', lambda event: self.seek_key(event, -10), add='+')
        self.root.bind_all('<Right>', lambda event: self.seek_key(event, 10), add='+')
        self.setup_drag_source()
        playerbar = ttk.Frame(root, padding=(12, 3, 12, 3)); playerbar.pack(fill='x')
        ttk.Button(playerbar, text='▶ Play selected', command=self.play_selected).pack(side='left', padx=3)
        ttk.Button(playerbar, text='⏸ Pause / Resume', command=self.pause_resume).pack(side='left', padx=3)
        ttk.Button(playerbar, text='⏪ -10 sec', command=lambda: self.seek_seconds(-10)).pack(side='left', padx=3)
        ttk.Button(playerbar, text='⏩ +10 sec', command=lambda: self.seek_seconds(10)).pack(side='left', padx=3)
        ttk.Button(playerbar, text='■ Stop', command=self.stop).pack(side='left', padx=3)
        ttk.Checkbutton(playerbar, text='Auto Play Next', variable=self.auto_next).pack(side='left', padx=8)
        ttk.Label(playerbar, textvariable=self.now_playing).pack(side='left', padx=12)
        timeline = ttk.Frame(root, padding=(15, 0, 15, 8)); timeline.pack(fill='x')
        ttk.Label(timeline, textvariable=self.elapsed_label, width=6).pack(side='left')
        self.timeline = ttk.Scale(timeline, from_=0, to=1, variable=self.timeline_value, orient='horizontal')
        self.timeline.pack(side='left', fill='x', expand=True, padx=8)
        ttk.Label(timeline, textvariable=self.duration_label, width=6).pack(side='left')
        self.timeline.bind('<ButtonPress-1>', self._timeline_press)
        self.timeline.bind('<ButtonRelease-1>', self._timeline_release)
        self.timeline.bind('<B1-Motion>', self._timeline_move)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.status = tk.StringVar(value='Ready. Choose ONE music folder to scan first.')
        ttk.Label(root, textvariable=self.status, padding=12).pack(fill='x')
        self._bind_playback_shortcut()
        self.refresh()
        if not DND_AVAILABLE:
            self.root.after(300, lambda: self.status.set(
                'Direct drag needs tkinterdnd2; use Reveal for Apple Music Drag and drag from Finder.'))
        self.root.after(150, self.poll_scan)
        self.root.after(100, self.poll_search)
        self.root.after(150, self.poll_copy)

    def setup_drag_source(self):
        """Register selected Treeview rows as native file drag payloads."""
        if not DND_AVAILABLE:
            return
        try:
            self.tree.drag_source_register(1, DND_FILES)
            self.tree.dnd_bind('<<DragInitCmd>>', self.drag_init)
            self.tree.dnd_bind('<<DragEndCmd>>', self.drag_end)
            self.drag_enabled = True
        except (tk.TclError, AttributeError) as exc:
            self.drag_enabled = False
            self.root.after(250, lambda: self.status.set(
                'Native drag unavailable on this Tk installation. Show in Finder still works.'))

    def drag_init(self, event):
        """Expose selected existing files OR entire folders to macOS drag targets.

        Dropping a folder onto Music asks Music to import supported audio inside it;
        the app never moves or deletes the original folder.
        """
        paths = list(self.tree.selection())
        row = self.tree.identify_row(self.tree.winfo_pointery() - self.tree.winfo_rooty()) if not paths else None
        if row and row not in paths:
            self.tree.selection_set(row)
            paths = [row]
        paths = [p for p in paths if Path(p).exists() and
                 (Path(p).is_dir() or (Path(p).is_file() and Path(p).suffix.lower() in EXTS))]
        if not paths:
            self.status.set('Select a folder or audio file to drag. Check your music drive.')
            return ('', DND_FILES, '')
        payload = self.root.tk.call('list', *paths)
        folders = sum(Path(p).is_dir() for p in paths)
        self.status.set(f'Dragging {len(paths)} item(s), including {folders} folder(s). Drop onto Apple Music or Finder.')
        return (COPY, DND_FILES, payload)

    def drag_end(self, event):
        self.status.set('Drag finished. Check Apple Music → Recently Added to confirm import.')

    def reveal_for_music(self):
        """Reliable fallback when TkDND cannot initiate a macOS-native drag."""
        paths = [Path(p) for p in self.tree.selection() if Path(p).exists()]
        if not paths:
            messagebox.showinfo('Apple Music import', 'Select a folder or audio file first.')
            return
        if sys.platform != 'darwin':
            messagebox.showerror('macOS only', 'This feature requires macOS.')
            return
        try:
            # Finder can select multiple entries in one window when in the same folder.
            subprocess.Popen(['/usr/bin/open', '-R', *[str(p) for p in paths]])
            self.status.set('Finder opened. Drag the selected folder(s) onto Apple Music to import.')
        except OSError as exc:
            messagebox.showerror('Finder error', str(exc))

    def _launch_player(self, path, offset=0.0):
        """Play with AVAudioPlayer when available, otherwise use plain afplay."""
        if AV_AUDIO_AVAILABLE:
            url = NSURL.fileURLWithPath_(str(path))
            player, error = AVAudioPlayer.alloc().initWithContentsOfURL_error_(url, None)
            if player is None:
                raise RuntimeError(f'AVFoundation could not open audio: {error}')
            player.prepareToPlay()
            duration = max(0.0, float(player.duration()))
            offset = offset if isinstance(offset, (int, float)) and 0 < offset < duration else 0.0
            player.setCurrentTime_(offset)
            if not player.play():
                raise RuntimeError('AVFoundation could not start playback')
            self.native_player = player
            self.track_duration = duration
            self.started_at = None
        else:
            # afplay's -s changes playback speed. Only AVAudioPlayer can seek.
            self.player = subprocess.Popen(['/usr/bin/afplay', path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            offset = 0.0
            self.track_duration = 0.0
            self.started_at = time.monotonic()
        self.playing_path = path
        self.position = offset
        self.paused = False
        self.play_generation += 1
        generation = self.play_generation
        self._reset_timeline(self.track_duration)
        self._update_timeline()
        self._set_playing_label()
        self.root.after(400, lambda: self.check_player(generation))

    def _set_playing_label(self):
        if self.playing_path:
            state = 'Paused' if self.paused else 'Playing'
            seconds = int(self.current_position())
            self.now_playing.set(f'{state}: {Path(self.playing_path).stem[:65]} '
                                 f'[{seconds // 60:02d}:{seconds % 60:02d}]')

    def current_position(self):
        if self.native_player is not None:
            return float(self.native_player.currentTime())
        if self.started_at is None or self.paused:
            return self.position
        return self.position + max(0.0, time.monotonic() - self.started_at)

    def play_selected(self, event=None):
        selection = self.tree.selection()
        if selection and self.browser_mode and Path(selection[0]).is_dir():
            self.navigate(selection[0]); return
        if not selection:
            messagebox.showinfo('Play', 'Select a track first.'); return
        path = selection[0]
        if not os.path.isfile(path):
            messagebox.showerror('File missing', 'Audio file not found. Check your music drive.'); return
        if sys.platform != 'darwin':
            messagebox.showerror('macOS only', 'Playback requires macOS.'); return
        # Snapshot only audio files in the selected track's physical folder.
        # This avoids jumping to another folder when browsing/searching.
        folder = Path(path).parent
        try:
            play_queue = [str(p) for p in sorted(folder.iterdir(), key=lambda p: p.name.casefold())
                          if os.path.isfile(p) and p.suffix.lower() in EXTS and not p.name.startswith('.')]
        except OSError:
            play_queue = [path]
        self.stop()
        self.play_queue = play_queue
        try:
            self._launch_player(path, self.memory['positions'].get(path, 0.0))
        except (OSError, RuntimeError) as exc:
            messagebox.showerror('Playback error', str(exc))

    def _player_active(self):
        if self.native_player is not None:
            return self.paused or bool(self.native_player.isPlaying())
        return self.player is not None and self.player.poll() is None

    def check_player(self, generation):
        if generation != self.play_generation or not self.playing_path:
            return
        if self._player_active():
            self._set_playing_label()
            self._update_timeline()
            self.root.after(400, lambda: self.check_player(generation))
        else:
            finished_path = self.playing_path
            self.memory['positions'].pop(finished_path, None)
            # A naturally finished track may advance only within its own folder.
            next_path = None
            if self.auto_next.get() and finished_path in self.play_queue:
                index = self.play_queue.index(finished_path)
                next_path = next((path for path in self.play_queue[index + 1:]
                                  if os.path.isfile(path)), None)
            self.native_player = None
            self.player = None
            self.paused = False
            self.playing_path = None
            self.started_at = None
            self.position = 0.0
            self.dragging_timeline = False
            self.timeline_drag_target = None
            if next_path:
                try:
                    self._launch_player(next_path)
                    if self.tree.exists(next_path):
                        self.tree.selection_set(next_path)
                        self.tree.see(next_path)
                    return
                except (OSError, RuntimeError) as exc:
                    self.now_playing.set(f'Auto Play error: {exc}')
                    self._update_timeline(finished=True)
                    return
            self.now_playing.set('Playback finished')
            self._update_timeline(finished=True)

    def pause_resume(self):
        if self.native_player is not None:
            if self.paused:
                self.native_player.play()
                self.paused = False
            else:
                self.native_player.pause()
                self.paused = True
            self._set_playing_label()
            return
        if self.player is None or self.player.poll() is not None:
            return
        try:
            if self.paused:
                self.player.send_signal(signal.SIGCONT)
                self.paused = False
                self.started_at = time.monotonic()
            else:
                self.position = self.current_position()
                self.player.send_signal(signal.SIGSTOP)
                self.paused = True
                self.started_at = None
            self._set_playing_label()
        except ProcessLookupError:
            self.player = None

    @staticmethod
    def _clock(seconds):
        seconds = max(0, int(seconds))
        return f'{seconds // 60:02d}:{seconds % 60:02d}'

    def _reset_timeline(self, duration):
        self.dragging_timeline = False
        self.timeline_drag_target = None
        self.timeline.configure(to=duration if duration > 0 else 1.0)
        self.timeline_value.set(0.0)
        self.elapsed_label.set('00:00')
        self.duration_label.set(self._clock(duration) if duration > 0 else '--:--')

    def _update_timeline(self, finished=False):
        if self.dragging_timeline:
            return
        current = self.track_duration if finished and self.track_duration else self.current_position()
        if self.track_duration:
            current = min(self.track_duration, max(0.0, current))
        self.timeline_value.set(current)
        self.elapsed_label.set(self._clock(current))

    def _timeline_press(self, event):
        if self.native_player is not None and self.playing_path and self.track_duration > 0:
            self._seek_to(self.timeline.get(event.x, event.y))
            self.dragging_timeline = True
            self.timeline_drag_target = None
        return 'break'

    def _timeline_move(self, event):
        if self.dragging_timeline:
            self.timeline_drag_target = self.timeline.get(event.x, event.y)
            self.timeline_value.set(self.timeline_drag_target)
            self.elapsed_label.set(self._clock(self.timeline_drag_target))
        return 'break'

    def _timeline_release(self, event):
        target = self.timeline_drag_target
        self.dragging_timeline = False
        self.timeline_drag_target = None
        if target is not None:
            self._seek_to(target)
        return 'break'

    def _seek_to(self, seconds):
        target = min(self.track_duration, max(0.0, seconds))
        self.native_player.setCurrentTime_(target)
        self.position = target
        self._update_timeline()
        self._set_playing_label()
        return target

    def _typing_focus(self, event):
        widget = getattr(event, 'widget', None)
        return isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, tk.Spinbox, ttk.Spinbox))

    def seek_seconds(self, seconds):
        """Move exactly 10 seconds using AVAudioPlayer's actual timeline."""
        if not self.playing_path:
            self.status.set('Play a song first, then use -10 sec / +10 sec.')
            return
        if self.native_player is None:
            messagebox.showinfo('Enable seeking',
                'Accurate seek needs PyObjC. Install it with:\n'
                'python3 -m pip install pyobjc-framework-AVFoundation\n'
                'Then restart DJ_SN Manager. Play/Pause still works without it.')
            return
        target = self._seek_to(self.current_position() + seconds)
        self.status.set(f'Seek {seconds:+d} seconds → {int(target // 60):02d}:{int(target % 60):02d}')

    def seek_key(self, event, seconds):
        if self._typing_focus(event):
            return None
        selection = self.tree.selection()
        if not selection or self.playing_path != selection[0]:
            return None
        self.seek_seconds(seconds)
        return 'break'

    def _stop_process(self):
        self.play_generation += 1
        if self.native_player is not None:
            self.native_player.stop()
            self.native_player = None
        if self.player is not None:
            try:
                if self.player.poll() is None:
                    if self.paused:
                        self.player.send_signal(signal.SIGCONT)
                    self.player.terminate()
                    try:
                        self.player.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        self.player.kill()
                        self.player.wait(timeout=1)
            except ProcessLookupError:
                pass
            self.player = None

    def stop(self):
        if self.native_player is not None and self.playing_path:
            positions = self.memory['positions']
            position = self.current_position()
            if self._player_active() and 0 < position < self.track_duration:
                positions[self.playing_path] = position
            else:
                positions.pop(self.playing_path, None)
        self._stop_process()
        self.paused = False
        self.playing_path = None
        self.started_at = None
        self.position = 0.0
        self.now_playing.set('Stopped')
        self.track_duration = 0.0
        self._reset_timeline(0.0)

    def close(self):
        if self.zip_exporting:
            messagebox.showinfo('Export in progress', 'Wait for the playlist ZIP export to finish.',
                                parent=self.root)
            return
        self.search_cancel.set()
        self._remember_folder_view()
        self.stop()
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.memory_path.parent,
                                             prefix='.navigation-', delete=False) as temporary:
                temporary_path = Path(temporary.name)
                try:
                    json.dump(self.memory, temporary)
                    temporary.flush()
                    temporary_path.replace(self.memory_path)
                finally:
                    temporary_path.unlink(missing_ok=True)
        except OSError as exc:
            messagebox.showwarning('Navigation memory', f'Could not save navigation memory: {exc}',
                                   parent=self.root)
        self.db.close()
        self.root.destroy()

    def _bind_playback_shortcut(self):
        # Tk's widget classes handle Space before a toplevel or all binding.
        # Run playback first so Treeview keeps its selection and buttons fire once.
        tag = 'DJ_SN_Playback'
        self.root.bind_class(tag, '<space>', self.space_play_pause)
        for modifier in ('Shift', 'Control', 'Command', 'Option'):
            self.root.bind_class(tag, f'<{modifier}-space>', lambda event: None)

        def add_tag(widget):
            widget.bindtags((tag, *widget.bindtags()))
            for child in widget.winfo_children():
                add_tag(child)

        add_tag(self.root)

    def space_play_pause(self, event=None):
        if event is not None and self._typing_focus(event):
            return None
        selection = self.tree.selection()
        if not selection:
            return None
        path = selection[0]
        if not os.path.isfile(path) or Path(path).suffix.lower() not in EXTS:
            return None
        if self.playing_path == path and self._player_active():
            self.pause_resume()
        else:
            self.play_selected()
        return 'break'

    def open_or_play(self, event=None):
        selection = self.tree.selection()
        if selection and self.browser_mode and Path(selection[0]).is_dir():
            self.navigate(selection[0])
        elif selection and os.path.isfile(selection[0]):
            self.play_selected()

    def _update_navigation_buttons(self):
        self.back_button.configure(state='normal' if self.back_history else 'disabled')
        self.forward_button.configure(state='normal' if self.forward_history else 'disabled')

    def _record_folder_visit(self, path):
        if path != self.current_folder:
            self.back_history.append(self.current_folder)
            self.forward_history.clear()
            self.current_folder = path
            self._update_navigation_buttons()

    def _show_folder(self, path):
        self.folder.set(path)
        self.browser_mode = True
        self.scope.set('folder')
        self.query.set('')
        self.refresh()

    def navigate(self, path):
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            messagebox.showerror('Folder unavailable', 'Folder not found. Is your music drive connected?')
            return
        self._show_folder(path)

    def _move_in_history(self, source, destination, unavailable_message):
        while source:
            path = source.pop()
            if os.path.isdir(path):
                destination.append(self.current_folder)
                self.current_folder = path
                self._show_folder(path)
                self._focus_active_track(path)
                self._update_navigation_buttons()
                return
        self._update_navigation_buttons()
        self.status.set(unavailable_message)

    def back(self):
        self._move_in_history(self.back_history, self.forward_history, 'No previous folder is available.')

    def forward(self):
        self._move_in_history(self.forward_history, self.back_history, 'No later folder is available.')

    def _focus_active_track(self, folder):
        track = self.playing_path
        # Treeview item IDs are full file paths from the destination listing.
        if self.displayed_folder != folder or not track or not self.tree.exists(track):
            return
        if not self._player_active():
            return
        self.tree.selection_set(track)
        self.tree.focus(track)
        self.tree.see(track)
        self.history_focus = (track, self.tree.yview()[0])

    def _folder_memory(self, folder):
        state = self.memory['folders'].get(folder)
        if not isinstance(state, dict):
            state = self.memory['folders'][folder] = {}
        return state

    def _remember_track_selection(self, event=None):
        if self.displayed_folder is None:
            return
        selected = self.tree.selection()
        focused = self.tree.focus()
        if focused in selected and self.tree.set(focused, 'ext') in EXTS:
            track = focused
        else:
            track = next((row for row in selected if self.tree.set(row, 'ext') in EXTS), None)
        if track and (self.history_focus is None or track != self.history_focus[0]):
            self.history_focus = None
            self._folder_memory(self.displayed_folder)['track'] = track

    def _remember_folder_view(self):
        if self.displayed_folder is not None:
            self._remember_track_selection()
            scroll = self.tree.yview()[0]
            # Automatic selection and scrolling are temporary. Remember later user changes.
            if self.history_focus is None or scroll != self.history_focus[1]:
                self._folder_memory(self.displayed_folder)['scroll'] = scroll

    def _restore_folder_view(self, folder):
        state = self._folder_memory(folder)
        track = state.get('track')
        if isinstance(track, str) and self.tree.exists(track) and self.tree.set(track, 'ext') in EXTS:
            self.tree.selection_set(track)
            self.tree.focus(track)
        scroll = state.get('scroll', 0.0)
        if isinstance(scroll, (int, float)) and 0 <= scroll <= 1:
            self.tree.yview_moveto(scroll)

    def up(self):
        current = Path(self.folder.get())
        self.navigate(current.parent)

    def set_music_library(self):
        start = Path(self.library_root)
        selected = filedialog.askdirectory(
            parent=self.root,
            title='Select Music Library',
            initialdir=str(start if start.is_dir() else Path.home()),
            mustexist=True
        )
        if not selected:
            return
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            temp = SETTINGS.with_suffix('.tmp')
            temp.write_text(
                json.dumps({'music_library': selected}, indent=2),
                encoding='utf-8'
            )
            temp.replace(SETTINGS)
        except OSError as exc:
            messagebox.showerror('Settings', str(exc))
            return
        self.library_root = selected
        self.navigate(selected)

    def home(self):
        self.navigate(self.library_root)

    def browse(self):
        existing = getattr(self, "_folder_browser", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return

        win = tk.Toplevel(self.root)
        self._folder_browser = win
        win.title("DJ_SN Folder Browser")
        win.geometry("760x520")
        win.transient(self.root)

        current = Path(self.folder.get()).expanduser()
        history = []
        folders = []
        generation = 0
        results = queue.Queue()

        path_var = tk.StringVar(value=str(current))
        status_var = tk.StringVar(value="Ready")

        top = ttk.Frame(win, padding=12)
        top.pack(fill="x")

        entry = ttk.Entry(top, textvariable=path_var)
        entry.pack(side="left", fill="x", expand=True)

        nav = ttk.Frame(win, padding=8)
        nav.pack(fill="x")

        body = ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)

        listing = tk.Listbox(body, font=("Arial", 13))
        listing.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(body, command=listing.yview)
        scroll.pack(side="right", fill="y")
        listing.configure(yscrollcommand=scroll.set)

        bottom = ttk.Frame(win, padding=12)
        bottom.pack(fill="x")

        ttk.Label(win, textvariable=status_var).pack(
            fill="x", padx=12, pady=4
        )

        def load(path, remember=True):
            nonlocal generation
            generation += 1
            token = generation
            target = Path(path).expanduser().absolute()

            listing.delete(0, tk.END)
            folders.clear()
            choose_button.configure(state="disabled")
            status_var.set("Loading folders...")

            def worker():
                try:
                    items = sorted(
                        [x for x in target.iterdir()
                         if not x.name.startswith(".")
                         and x.name.casefold() not in ("$recycle.bin", "system volume information")
                         and x.is_dir()],
                        key=lambda x: x.name.casefold()
                    )
                    results.put((token, target, items, None, remember))
                except OSError as exc:
                    results.put((token, target, [], str(exc), remember))

            threading.Thread(target=worker, daemon=True).start()

        def poll():
            nonlocal current
            if not win.winfo_exists():
                return

            try:
                while True:
                    token, target, items, error, remember = results.get_nowait()

                    if token != generation:
                        continue

                    if error:
                        status_var.set(error)
                        continue

                    if remember and target != current:
                        history.append(current)

                    current = target
                    path_var.set(str(current))
                    folders[:] = items

                    listing.delete(0, tk.END)
                    for item in folders:
                        listing.insert(tk.END, item.name)

                    status_var.set(f"{len(folders)} folders")
                    choose_button.configure(state="normal")

            except queue.Empty:
                pass

            win.after(100, poll)

        def open_selected(event=None):
            selected = listing.curselection()
            if selected:
                load(folders[selected[0]])

        def back_folder():
            if history:
                load(history.pop(), False)

        def choose():
            selected = listing.curselection()
            target = folders[selected[0]] if selected else current
            win.destroy()
            self.navigate(target)

        ttk.Button(top, text="Go",
                   command=lambda: load(path_var.get())).pack(
                       side="left", padx=6
                   )

        ttk.Button(nav, text="Back",
                   command=back_folder).pack(side="left", padx=3)

        ttk.Button(nav, text="Up",
                   command=lambda: load(current.parent)).pack(
                       side="left", padx=3
                   )

        ttk.Button(nav, text="Home",
                   command=lambda: load(self.library_root)).pack(
                       side="left", padx=3
                   )

        ttk.Button(nav, text="Drives",
                   command=lambda: load("/Volumes")).pack(
                       side="left", padx=3
                   )

        ttk.Button(bottom, text="Cancel",
                   command=win.destroy).pack(side="right", padx=4)

        choose_button = ttk.Button(
            bottom, text="Choose Folder", command=choose
        )
        choose_button.pack(side="right", padx=4)

        listing.bind("<Double-Button-1>", open_selected)
        entry.bind("<Return>", lambda e: load(path_var.get()))
        win.bind("<Escape>", lambda e: win.destroy())

        load(current, False)
        poll()

    def show_folder_tracks(self):
        self.browser_mode = False
        self.scope.set('folder')
        self.refresh()

    def show_all(self):
        self.browser_mode = False
        self.query.set('')
        self.scope.set('all')
        self.refresh()

    def scan(self):
        base = Path(self.folder.get()).expanduser()
        if not base.is_dir():
            messagebox.showerror('Folder missing', 'Choose an existing folder on your music drive.')
            return
        if str(base) in ('/', '/Volumes', str(Path.home())):
            messagebox.showwarning('Too broad', 'Select the your music drive or a music folder.')
            return
        if self.scanning:
            return
        self.scanning = True
        self.scan_button.configure(state='disabled')
        self.status.set('Scanning in background; you can still use the app...')
        threading.Thread(target=self.scan_worker, args=(str(base),), daemon=True).start()

    def scan_worker(self, base):
        # Separate SQLite connection: the worker never touches Tk widgets.
        connection = None
        count = 0
        try:
            connection = sqlite3.connect(DB, timeout=30)
            connection.execute('PRAGMA busy_timeout=30000')
            for paths in visible_audio_batches(base):
                batch = [(str(p), p.stem, str(p.parent), p.suffix.lower()) for p in paths]
                count += len(batch)
                if batch:
                    connection.executemany('INSERT INTO tracks(path,title,folder,ext) VALUES(?,?,?,?) '
                                           'ON CONFLICT(path) DO UPDATE SET title=excluded.title, '
                                           'folder=excluded.folder, ext=excluded.ext', batch)
                    connection.commit()
                if count and count % 2000 < len(batch):
                    self.scan_queue.put(('progress', count))
            self.scan_queue.put(('done', count))
        except Exception as exc:
            self.scan_queue.put(('error', str(exc)))
        finally:
            if connection:
                connection.close()

    def poll_scan(self):
        try:
            while True:
                kind, value = self.scan_queue.get_nowait()
                if kind == 'progress':
                    self.status.set(f'Scanning... {value:,} audio files encountered')
                elif kind == 'done':
                    self.scanning = False
                    self.scan_button.configure(state='normal')
                    self.search()
                    if not search_text(self.query.get()):
                        self.status.set(f'Scan complete: {value:,} files checked. Catalog saved. Display is filtered to selected scope.')
                elif kind == 'error':
                    self.scanning = False
                    self.scan_button.configure(state='normal')
                    messagebox.showerror('Scan interrupted', value)
                    self.refresh()
        except queue.Empty:
            pass
        self.root.after(150, self.poll_scan)

    def search(self, event=None):
        self._start_search(None)
        self.refresh()

    def _start_search(self, key):
        if key == self.search_key:
            return
        self.search_cancel.set()
        self.search_key = key
        self.search_cancel = cancelled = threading.Event()
        self.search_result = None
        self.search_complete = key is None
        if key is not None:
            threading.Thread(target=self._search_worker, args=(*key, cancelled), daemon=True).start()

    def _search_worker(self, library, folder, term, cancelled):
        matches = search_matcher(term)
        base = search_base(library, folder)
        try:
            indexed_rows, indexed, stored, playlist = load_indexed_search(
                self.search_database, library, folder, matches, cancelled.is_set)
        except sqlite3.Error:
            if not cancelled.is_set():
                self.search_results.put((cancelled, None, True))
            return
        if cancelled.is_set():
            return
        if base is None:
            self.search_results.put((cancelled, search_result(indexed_rows, indexed, stored, playlist), True))
            return

        early = search_result(indexed_rows, indexed, stored, playlist, ' | Searching disk…')
        self.search_results.put((cancelled, early, False))
        partial = False

        def unreadable(error):
            nonlocal partial
            partial = True

        rows = find_audio_on_disk(base, matches, cancelled.is_set, unreadable)
        if not cancelled.is_set():
            rows.update(indexed_rows)
            status = ' | Some folders were unavailable' if partial else ''
            self.search_results.put((cancelled, search_result(rows, indexed, stored, playlist, status), True))

    def poll_search(self):
        try:
            while True:
                token, result, complete = self.search_results.get_nowait()
                if token is self.search_cancel:
                    self.search_result = result
                    self.search_complete = complete
                    self._render_search_results()
        except queue.Empty:
            pass
        self.root.after(100, self.poll_search)

    def _render_search_results(self):
        selection, focus = self.tree.selection(), self.tree.focus()
        scroll = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        result = self.search_result
        if result is None:
            message = 'Could not read the music catalog.' if self.search_complete else 'Searching catalog…'
            self.status.set(message)
            return
        self._show_catalog_rows(result.rows)
        self.tree.selection_set([path for path in selection if self.tree.exists(path)])
        if focus and self.tree.exists(focus):
            self.tree.focus(focus)
        self.tree.yview_moveto(scroll)
        self._catalog_status(self.search_key[1], result.matches, result.indexed, result.stored,
                             result.playlist, result.status)

    def _show_catalog_rows(self, rows):
        for path, title, folder, ext, selected in rows:
            self.tree.insert('', 'end', iid=path,
                             values=(title, folder, ext, 'YES' if selected else '', path))

    def _catalog_status(self, folder, matches, indexed, stored, playlist, status=''):
        label = Path(folder).name if folder is not None else 'Entire library'
        self.status.set(f'{label}: {matches:,} matching | Indexed: {indexed:,} in library / {stored:,} stored | '
                        f'Playlist: {playlist:,} | Showing {min(matches, 2000):,} of {matches:,}{status}')

    def refresh(self):
        self._remember_folder_view()
        self.displayed_folder = None
        self.history_focus = None
        self.tree.delete(*self.tree.get_children())
        term = search_text(self.query.get())
        current_folder = self.folder.get() if self.scope.get() == 'folder' else None
        self._start_search((self.library_root, current_folder, term) if term else None)
        if term:
            self.browser_mode = False
            self._render_search_results()
            return
        # Finder-style view: immediate subfolders AND audio files in the same list.
        # Only reads the current directory; never recursively scans the music drive.
        if self.browser_mode and not self.query.get().strip() and self.scope.get() == 'folder':
            base = Path(os.path.abspath(os.path.expanduser(self.folder.get())))
            if not os.path.isdir(base):
                self.status.set('Music library unavailable. Connect your drive and try Home.')
                return
            try:
                entries = list(base.iterdir())
                folders = sorted((p for p in entries if os.path.isdir(p) and not p.name.startswith('.')
                                  and p.name not in ('$RECYCLE.BIN', 'System Volume Information')),
                                 key=lambda p: p.name.casefold())
                audio = sorted((p for p in entries if os.path.isfile(p) and p.suffix.lower() in EXTS
                                and not p.name.startswith('.')), key=lambda p: p.name.casefold())
                for p in folders:
                    self.tree.insert('', 'end', iid=str(p), values=('📁 ' + p.name, str(base), 'Folder', '', str(p)))
                # Check selection flags in a single query for the current folder.
                selected = {path for (path,) in self.db.execute(
                    'SELECT path FROM tracks WHERE folder=? AND selected=1', (str(base),))}
                for p in audio:
                    self.tree.insert('', 'end', iid=str(p),
                                     values=(p.name, str(base), p.suffix.lower(),
                                             'YES' if str(p) in selected else '', str(p)))
                folder = str(base)
                self._record_folder_visit(folder)
                self.displayed_folder = folder
                self.memory['last_folder'] = folder
                self._restore_folder_view(folder)
                self.status.set(f'{base.name}: {len(folders)} folders | {len(audio)} audio files | '
                                'Double-click folder to open / song to play')
            except OSError as exc:
                self.status.set(f'Cannot read folder: {exc}')
            return
        self.browser_mode = False
        # Catalog filtering never rescans the disk.
        library_condition, library_args = self.library_filter()
        conditions = [library_condition]
        args = list(library_args)
        if current_folder is not None:
            folder_condition, folder_args = folder_filter(current_folder)
            conditions.append(folder_condition)
            args.extend(folder_args)
        where = ' WHERE ' + ' AND '.join(conditions)
        sql = ('SELECT path,title,folder,ext,selected FROM tracks' + where
               + ' ORDER BY title COLLATE NOCASE LIMIT 2000')
        self._show_catalog_rows(self.db.execute(sql, args))
        matches = self.db.execute('SELECT COUNT(*) FROM tracks' + where, args).fetchone()[0]
        indexed, playlist = self.db.execute(
            'SELECT COUNT(*), COUNT(CASE WHEN selected=1 THEN 1 END) FROM tracks WHERE ' + library_condition,
            library_args).fetchone()
        stored = self.db.execute('SELECT COUNT(*) FROM tracks').fetchone()[0]
        self._catalog_status(current_folder, matches, indexed, stored, playlist)

    def select(self):
        paths = self.tree.selection()
        if not paths:
            messagebox.showinfo('Select tracks', 'Select one or more tracks from the list first.'); return
        paths = [p for p in paths if Path(p).is_file() and Path(p).suffix.lower() in EXTS]
        if not paths:
            messagebox.showinfo('Select tracks', 'Select audio files, not folders.'); return
        # Register files not yet indexed, without scanning the entire disk.
        self.db.executemany(
            'INSERT INTO tracks(path,title,folder,ext,selected) VALUES(?,?,?,?,1) '
            'ON CONFLICT(path) DO UPDATE SET selected=1',
            [(p, Path(p).stem, str(Path(p).parent), Path(p).suffix.lower()) for p in paths])
        self.db.commit(); self.search()

    def show_in_finder(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo('Show in Finder', 'Select one song first.')
            return
        path = Path(selection[0])
        if not path.exists():
            messagebox.showerror('File missing', 'File or folder not found. Connect your music drive and try again.')
            return
        if sys.platform != 'darwin':
            messagebox.showerror('macOS only', 'Show in Finder is available on macOS.')
            return
        try:
            subprocess.Popen(['/usr/bin/open', str(path) if path.is_dir() else '-R', *([] if path.is_dir() else [str(path)])])
        except OSError as exc:
            messagebox.showerror('Finder error', str(exc))

    def copy_folders_to_icloud(self):
        """Copy selected real folders into iCloud Drive without touching the originals."""
        if self.copying:
            messagebox.showinfo('iCloud copy', 'A copy is already running.')
            return
        folders = [Path(p) for p in self.tree.selection() if Path(p).is_dir()]
        if not folders:
            messagebox.showinfo('Select folders',
                'In folder browser view, select one or more folders (Cmd/Shift), then try again.')
            return
        # Prevent copying a parent and its child twice in the same batch.
        folders = sorted(set(p.resolve() for p in folders), key=lambda p: (len(p.parts), str(p)))
        selected = []
        for folder in folders:
            if not any(parent == folder or parent in folder.parents for parent in selected):
                selected.append(folder)
        icloud = Path.home() / 'Library/Mobile Documents/com~apple~CloudDocs'
        if not icloud.is_dir():
            messagebox.showerror('iCloud Drive unavailable',
                'iCloud Drive folder was not found. Enable iCloud Drive in macOS System Settings first.')
            return
        destination = filedialog.askdirectory(title='Choose destination inside iCloud Drive', initialdir=str(icloud))
        if not destination:
            return
        target_root = Path(destination).resolve()
        if target_root != icloud.resolve() and icloud.resolve() not in target_root.parents:
            messagebox.showerror('Choose iCloud Drive', 'Destination must be inside iCloud Drive.')
            return
        for folder in selected:
            if folder == target_root or folder in target_root.parents:
                messagebox.showerror('Invalid destination', 'Cannot copy a folder into itself or its subfolder.')
                return
        names = [folder.name for folder in selected]
        if len(names) != len(set(names)):
            messagebox.showerror('Duplicate folder names',
                'Selected folders have matching names. Copy them in separate batches to avoid mixing contents.')
            return
        if not messagebox.askyesno('Confirm iCloud copy',
                f'Copy {len(selected)} complete folder(s) to:\n{target_root}\n\n'
                'Original files will remain unchanged. Existing destination files will be skipped.\n\n'
                'Continue?'):
            return
        self.copying = True
        self.copy_button.configure(state='disabled')
        self.status.set('Preparing iCloud copy...')
        threading.Thread(target=self._copy_worker, args=(selected, target_root), daemon=True).start()

    def _copy_worker(self, folders, target_root):
        copied = skipped = errors = 0
        try:
            total = 0
            for folder in folders:
                for _, _, files in os.walk(folder):
                    total += len(files)
            done = 0
            for folder in folders:
                for directory, dirs, files in os.walk(folder):
                    source_dir = Path(directory)
                    relative = source_dir.relative_to(folder)
                    destination_dir = target_root / folder.name / relative
                    destination_dir.mkdir(parents=True, exist_ok=True)
                    for name in files:
                        src = source_dir / name
                        dst = destination_dir / name
                        done += 1
                        created = False
                        try:
                            if src.is_symlink():
                                skipped += 1  # Do not follow symbolic links outside the library.
                            elif dst.exists() or dst.is_symlink():
                                skipped += 1  # Never overwrite existing iCloud files.
                            else:
                                # Exclusive creation avoids replacing a pre-existing file.
                                with src.open('rb') as source, dst.open('xb') as output:
                                    created = True
                                    shutil.copyfileobj(source, output, length=1024 * 1024)
                                shutil.copystat(src, dst)
                                copied += 1
                        except FileExistsError:
                            skipped += 1
                        except OSError as exc:
                            errors += 1
                            # Remove an incomplete new copy, but never touch an existing file.
                            if created:
                                try:
                                    dst.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            self.copy_queue.put(('error_detail', f'{src.name}: {exc}'))
                        if done % 10 == 0 or done == total:
                            self.copy_queue.put(('progress', (done, total, copied, skipped, errors)))
            self.copy_queue.put(('done', (copied, skipped, errors, str(target_root))))
        except Exception as exc:
            self.copy_queue.put(('failed', str(exc)))

    def poll_copy(self):
        try:
            while True:
                kind, value = self.copy_queue.get_nowait()
                if kind == 'progress':
                    done, total, copied, skipped, errors = value
                    self.status.set(f'iCloud copy: {done:,}/{total:,} files processed | '
                                    f'{copied:,} copied, {skipped:,} skipped, {errors:,} errors')
                elif kind == 'done':
                    copied, skipped, errors, destination = value
                    self.copying = False
                    self.copy_button.configure(state='normal')
                    self.status.set(f'iCloud copy finished: {copied:,} copied, {skipped:,} skipped, {errors:,} errors')
                    messagebox.showinfo('iCloud copy finished',
                        f'Copied: {copied:,}\nSkipped (existing or links): {skipped:,}\n'
                        f'Errors: {errors:,}\n\nDestination: {destination}\n\n'
                        'macOS may continue uploading to iCloud in the background.')
                elif kind == 'failed':
                    self.copying = False
                    self.copy_button.configure(state='normal')
                    messagebox.showerror('iCloud copy failed', value)
                elif kind == 'error_detail':
                    print('iCloud copy error:', value, file=sys.stderr)
        except queue.Empty:
            pass
        self.root.after(150, self.poll_copy)

    def export_tracks(self, scope, playlist=False):
        if scope == 'selected':
            sources = [Path(p) for p in self.tree.selection()]
        elif scope == 'current':
            sources = [Path(self.folder.get())]
        else:
            sources = [Path(self.library_root)]
        if not sources or any(not p.exists() for p in sources):
            messagebox.showwarning('Export', 'Select existing tracks or folders and connect the disk.')
            return
        suffix = '.m3u8' if playlist else '.csv'
        destination = filedialog.asksaveasfilename(defaultextension=suffix,
            initialfile='DJ_SN_' + sources[0].stem + suffix,
            filetypes=[('Playlist' if playlist else 'CSV files', '*' + suffix)])
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != suffix or target.is_symlink():
            messagebox.showerror('Export', 'Choose a new CSV or M3U8 file, not an audio file or link.')
            return
        if getattr(self, 'exporting', False):
            return
        self.exporting = True
        self.status.set('Exporting tracks in background...')
        result = queue.Queue()
        def worker():
            try:
                paths = {}
                def fail(exc):
                    raise exc
                for source in sources:
                    if source.is_file():
                        candidates = [source]
                    else:
                        candidates = (Path(d) / n for d, dirs, files in os.walk(source, onerror=fail)
                                      for n in files if not n.startswith('.'))
                    for p in candidates:
                        if p.suffix.lower() in EXTS and p.is_file() and not p.name.startswith('.'):
                            paths[str(p)] = p
                if not paths:
                    raise ValueError('No audio tracks found.')
                ordered = sorted(paths.values(), key=lambda p: str(p).casefold())
                if playlist and any('\n' in str(p) or '\r' in str(p) for p in ordered):
                    raise ValueError('A filename contains a line break; cannot export M3U8.')
                temp = target.with_name('.' + target.name + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    with temp.open('x', encoding='utf-8' if playlist else 'utf-8-sig', newline='') as f:
                        if playlist:
                            f.write('#EXTM3U\n')
                            for p in ordered:
                                f.write(str(p.absolute()) + '\n')
                        else:
                            writer = csv.writer(f)
                            writer.writerow(['Title', 'Artist', 'Duration Seconds', 'BPM', 'Folder', 'Extension', 'File Path'])
                            for p in ordered:
                                title, artist, duration, bpm = p.stem, '', '', ''
                                try:
                                    from Foundation import NSURL
                                    from AVFoundation import AVURLAsset
                                    from CoreMedia import CMTimeGetSeconds
                                    import math

                                    asset = AVURLAsset.URLAssetWithURL_options_(
                                        NSURL.fileURLWithPath_(str(p)), None
                                    )

                                    seconds = CMTimeGetSeconds(asset.duration())
                                    if math.isfinite(seconds) and seconds >= 0:
                                        duration = round(seconds, 2)

                                    for item in asset.metadata():
                                        key = str(item.identifier()).lower()
                                        common = str(item.commonKey()).lower()
                                        value = item.stringValue()

                                        if value is None:
                                            continue

                                        if common == 'title' or key == 'id3/tit2':
                                            title = str(value)
                                        elif common == 'artist' or key == 'id3/tpe1':
                                            artist = str(value)
                                        elif key.endswith(('tbpm', 'tmpo', 'bpm')):
                                            bpm = str(value)

                                except Exception:
                                    pass
                                writer.writerow([title, artist, duration, bpm, str(p.parent), p.suffix.lower(), str(p.absolute())])
                    os.replace(temp, target)
                finally:
                    temp.unlink(missing_ok=True)
                result.put((True, f'Exported {len(ordered):,} tracks to:\n{target}'))
            except Exception as exc:
                result.put((False, str(exc)))
        def poll():
            try:
                ok, msg = result.get_nowait()
            except queue.Empty:
                self.root.after(150, poll)
                return
            self.exporting = False
            self.status.set(msg)
            (messagebox.showinfo if ok else messagebox.showerror)('Track export', msg)
        threading.Thread(target=worker, daemon=True).start()
        self.root.after(150, poll)

    def library_filter(self):
        return library_filter(self.library_root)

    def export_playlist_zip(self):
        if self.zip_exporting:
            return

        choice = messagebox.askyesnocancel(
            'Export Playlist + Audio (ZIP)',
            'Use the saved playlist?\n\n'
            'Yes: Export the saved playlist selection.\n'
            'No: Choose an M3U or M3U8 playlist.',
            parent=self.root)
        if choice is None:
            return
        source = None
        entries = []
        name = 'DJ_SN_Playlist'
        if choice:
            entries = [(path, None) for (path,) in self.db.execute(
                'SELECT path FROM tracks WHERE selected=1 AND ' + self.library_filter()[0] + ' ORDER BY title COLLATE NOCASE', self.library_filter()[1])]
            if not entries:
                messagebox.showwarning('Export Playlist + Audio (ZIP)',
                                       'Add tracks to the playlist first.', parent=self.root)
                return
        else:
            selected = filedialog.askopenfilename(
                title='Choose an M3U or M3U8 playlist', parent=self.root,
                filetypes=[('M3U playlists', ('*.m3u', '*.m3u8'))])
            if not selected:
                return
            source = Path(selected)
            name = source.stem

        self.zip_exporting = True
        self.zip_button.state(['disabled'])
        result = queue.Queue()
        progress_window = tk.Toplevel(self.root)
        progress_window.title('Export Playlist + Audio (ZIP)')
        progress_window.transient(self.root)
        progress_window.protocol('WM_DELETE_WINDOW', lambda: None)
        panel = ttk.Frame(progress_window, padding=16)
        panel.pack(fill='both', expand=True)
        progress_text = tk.StringVar(value='Checking playlist entries…')
        ttk.Label(panel, textvariable=progress_text, width=58, wraplength=430).pack(fill='x')
        progress_bar = ttk.Progressbar(panel, mode='indeterminate')
        progress_bar.pack(fill='x', pady=(10, 0))
        progress_bar.start(15)

        def finish():
            progress_bar.stop()
            progress_window.destroy()
            self.zip_exporting = False
            self.zip_button.state(['!disabled'])

        def preflight():
            try:
                mounts = Path('/Volumes')
                volumes = ([volume for volume in mounts.iterdir()
                            if not volume.is_symlink() and volume.is_dir()]
                           if mounts.is_dir() else [])
                playlist = read_zip_playlist(source) if source else entries
                base = source.parent if source else Path.cwd()
                plan = plan_playlist_zip(playlist, base, volumes,
                                         lambda msg: result.put(('status', msg)))
                result.put(('plan', (len(playlist), *plan)))
            except (OSError, ValueError) as exc:
                result.put(('error', str(exc)))

        def export(folder, audio, manifest):
            try:
                target, size = write_playlist_zip(
                    folder, name, audio, manifest,
                    lambda *details: result.put(('progress', details)))
                result.put(('done', (target, size)))
            except (OSError, ValueError, RuntimeError, zipfile.LargeZipFile) as exc:
                result.put(('error', str(exc)))

        estimate = ''

        def poll():
            nonlocal estimate
            try:
                while True:
                    kind, value = result.get_nowait()
                    if kind == 'status':
                        progress_text.set(value)
                    elif kind == 'plan':
                        entry_count, audio, manifest, missing = value
                        if missing:
                            finish()
                            self._show_missing_zip_audio(missing)
                            return
                        estimate = _format_zip_size(_zip_size(audio, manifest))
                        progress_bar.stop()
                        progress_text.set(
                            f'{entry_count:,} entries · {len(audio):,} audio files\n'
                            f'Estimated ZIP size: {estimate}')
                        folder = filedialog.askdirectory(
                            title=f'Choose ZIP destination (estimated {estimate})',
                            mustexist=True, parent=progress_window)
                        if not folder:
                            finish()
                            return
                        progress_bar.configure(mode='determinate', maximum=100, value=0)
                        threading.Thread(target=export, args=(Path(folder), audio, manifest),
                                         daemon=True).start()
                    elif kind == 'progress':
                        copied, total, number, count = value
                        progress_bar.configure(value=100 * copied / total if total else 100)
                        progress_text.set(
                            f'Writing audio {number:,} / {count:,} · {_format_zip_size(copied)} copied\n'
                            f'Estimated ZIP size: {estimate}')
                    elif kind == 'done':
                        target, size = value
                        finish()
                        self.status.set(f'Exported playlist ZIP: {target.name}')
                        messagebox.showinfo('Playlist ZIP exported',
                                            f'{target}\n\nZIP size: {_format_zip_size(size)}',
                                            parent=self.root)
                        return
                    elif kind == 'error':
                        finish()
                        messagebox.showerror('Playlist ZIP export failed', value, parent=self.root)
                        return
            except queue.Empty:
                self.root.after(100, poll)

        threading.Thread(target=preflight, daemon=True).start()
        self.root.after(100, poll)

    def _show_missing_zip_audio(self, missing):
        window = tk.Toplevel(self.root)
        window.title('Missing playlist audio')
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, wraplength=650, text=(
            f'{len(missing):,} playlist entries could not be resolved. '
            'Connect the original drives or correct the paths, then retry the export.'
        )).pack(anchor='w', pady=(0, 8))
        report = ScrolledText(frame, width=90, height=15, wrap='word')
        report.pack(fill='both', expand=True)
        report.insert('end', '\n'.join(f'{number}. {reference}\n   {reason}'
                                       for number, reference, reason in missing))
        report.configure(state='disabled')
        ttk.Button(frame, text='Close', command=window.destroy).pack(anchor='e', pady=(8, 0))

    def export_m3u8(self):
        # Use persistent playlist selections; this does not move or copy audio.
        tracks = self.db.execute(
            'SELECT title, path FROM tracks WHERE selected=1 AND ' + self.library_filter()[0] + ' ORDER BY title COLLATE NOCASE', self.library_filter()[1]
        ).fetchall()
        if not tracks:
            messagebox.showinfo('Rekordbox playlist',
                                'First select songs and click Add to Playlist.')
            return
        destination = filedialog.asksaveasfilename(
            defaultextension='.m3u8', initialfile='DJ_SN_PLAYLIST.m3u8',
            filetypes=[('M3U8 playlists', '*.m3u8')])
        if not destination:
            return
        missing = [path for _, path in tracks if not Path(path).is_file()]
        if missing:
            messagebox.showwarning('Missing audio files',
                                   f'{len(missing):,} selected files cannot be found. '
                                   'Connect your music drive before exporting. Nothing was exported.')
            return
        try:
            with open(destination, 'w', encoding='utf-8', newline='\n') as file:
                file.write('#EXTM3U\n')
                for title, path in tracks:
                    # Absolute paths preserve the original music files on your music drive.
                    file.write(str(Path(path)) + '\n')
            self.status.set(f'Exported Rekordbox playlist: {len(tracks):,} tracks')
            messagebox.showinfo('Playlist exported',
                f'Exported {len(tracks):,} tracks to:\n{destination}\n\n'
                'Keep your music drive connected. Import the M3U8 into rekordbox; '
                'if your rekordbox version does not accept it, we can use its playlist import workflow.')
        except OSError as exc:
            messagebox.showerror('Export failed', str(exc))

    def export_full(self):
        destination = filedialog.asksaveasfilename(
            defaultextension='.csv', initialfile='DJ_SN_FULL_LIBRARY.csv',
            filetypes=[('CSV files', '*.csv')])
        if not destination:
            return
        try:
            with open(destination, 'w', encoding='utf-8-sig', newline='') as file:
                writer = csv.writer(file)
                writer.writerow(['Title', 'Folder', 'Extension', 'File Path'])
                cursor = self.db.execute(
                    'SELECT title, folder, ext, path FROM tracks WHERE ' + self.library_filter()[0] + ' ORDER BY path', self.library_filter()[1])
                count = 0
                while True:
                    batch = cursor.fetchmany(2000)
                    if not batch:
                        break
                    writer.writerows(batch)
                    count += len(batch)
            messagebox.showinfo('Export complete', f'Exported {count:,} tracks to:\n{destination}')
            self.status.set(f'Full library exported: {count:,} tracks')
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror('Export failed', str(exc))

    def export_folders(self):
        destination = filedialog.asksaveasfilename(
            defaultextension='.csv', initialfile='DJ_SN_FOLDER_STRUCTURE.csv',
            filetypes=[('CSV files', '*.csv')])
        if not destination:
            return
        try:
            # Count tracks directly in each folder; include parent folders
            # so the CSV represents the full hierarchy.
            direct = dict(self.db.execute(
                'SELECT folder, COUNT(*) FROM tracks WHERE ' + self.library_filter()[0] + ' GROUP BY folder', self.library_filter()[1]))
            all_folders = set(direct)
            root_path = Path(self.library_root)
            for folder in list(direct):
                current = Path(folder)
                while current != current.parent:
                    if current == root_path:
                        all_folders.add(str(current))
                        break
                    current = current.parent
                    all_folders.add(str(current))
                    if current == Path('/Volumes'):
                        break
            with open(destination, 'w', encoding='utf-8-sig', newline='') as file:
                writer = csv.writer(file)
                writer.writerow(['Folder Path', 'Parent Folder', 'Direct Track Count'])
                for folder in sorted(all_folders, key=str.casefold):
                    writer.writerow([folder, str(Path(folder).parent), direct.get(folder, 0)])
            messagebox.showinfo('Export complete', f'Exported {len(all_folders):,} folders to:\n{destination}')
            self.status.set(f'Folder structure exported: {len(all_folders):,} folders')
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror('Export failed', str(exc))

    def export(self):
        destination = filedialog.asksaveasfilename(defaultextension='.csv', initialfile='DJ_SN_PLAYLIST.csv',
                                                   filetypes=[('CSV files','*.csv')])
        if not destination: return
        rows = self.db.execute('SELECT title,folder,path FROM tracks WHERE selected=1 AND ' + self.library_filter()[0] + ' ORDER BY title COLLATE NOCASE', self.library_filter()[1]).fetchall()
        with open(destination, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f); writer.writerow(['Title','Folder','File Path']); writer.writerows(rows)
        messagebox.showinfo('Export complete', f'Exported {len(rows)} tracks.\nCSV is a planning list, not a rekordbox playlist import.')

if __name__ == '__main__':
    if DND_AVAILABLE:
        try:
            root = TkinterDnD.Tk()
        except Exception as exc:
            print('Native drag support could not start:', exc, file=sys.stderr)
            print('Starting standard Tkinter mode; Show in Finder remains available.', file=sys.stderr)
            DND_AVAILABLE = False
            root = tk.Tk()
    else:
        root = tk.Tk()
    App(root)
    root.mainloop()
