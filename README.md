# DJ_SN Music Library Manager

### Version 3.24.5 — Standalone macOS Beta

A desktop music library management and playback
application designed for DJs, music producers
and audio professionals.

Developed by Stergios Nikolaou.

## Features

- Music library scanning and indexing
- Advanced music search
- Native macOS audio playback
- Audio metadata management
- Playlist creation and management
- CSV and M3U8 export
- Playlist and audio ZIP export
- Drag-and-drop functionality
- Background processing
- External storage support
- SQLite database integration
- Custom music library navigation
- Playback controls, adjustable playback volume (0–100%), and Auto Play Next
- Adjustable track text and row size for smaller displays

## Smart Search Engine

- Type part of a filename and press Enter or click Find. Filename searches accept queries with or without the audio extension and ignore differences in case, accents, and repeated whitespace.
- Entire library searches the configured music root. Current folder limits results to the current folder and its descendants within the library. Matching files on the mounted drive appear even if they have never been indexed. Tracks with the same filename in different folders are shown separately.
- Search runs in the background without interrupting playback. Indexed matches can appear first while the drive is searched. Starting another search supersedes the previous one.
- The list displays up to 2,000 search results. The status line shows the total number of matches.
- The status line distinguishes indexed tracks in the configured library from all stored database rows. Hidden macOS metadata files and rows outside the library are excluded from the in-library count.

## Smart Navigation & Track Memory

- Use Back and Forward to retrace folder visits during the current session. Opening a new folder after going back discards the forward path.
- Back and Forward highlight and reveal the active track when its full path is in the destination folder, including while paused. The player continues unchanged. Other folders restore their remembered selection and scroll.
- The folder browser remembers the last visited folder, the last track selected in each folder, and each folder's scroll position across app restarts.
- Select a track and use Play selected, double-click it, or press Space to continue from its saved playback position. Finished tracks start from the beginning. Auto Play Next starts the next track from the beginning.
- Browsing and restoring a selection leave the current player alone. A file or folder that is unavailable is skipped or shown as unavailable.
- The app saves this memory locally on Quit in `navigation_memory.json`, alongside the existing catalog and settings.

## Playback shortcuts

- The red close button hides the main window and keeps playback running. Click the app icon in the Dock to reopen it. Use Command-Q or the app menu’s Quit command to exit.

- Adjust Volume beside the timeline to change the app’s playback volume immediately. The last setting is remembered; it does not change the Mac’s system volume or an external mixer.

- Click the progress bar to seek immediately, or drag to preview a position and release to seek. Both work during playback and pause.
- Press Space to play the selected track. Press it again to pause or resume. Selecting a different track and pressing Space starts that track.
- Space inserts a space as usual in search and other text fields.

## Desktop and Mobile Integration

The desktop application supports playlist and audio
transfer to a companion Flutter-based iOS music player
through portable ZIP archives.

## Technology

- Python
- Tkinter
- SQLite
- AVFoundation
- PyObjC
- TkinterDnD2
- Flutter companion application

## Installation

[Download the standalone macOS ARM64 ZIP](https://github.com/stergiosnikol/DJ-SN-Music-Library-Manager-Public/releases/download/v3.24.5/DJ_SN_Music_Library_Manager_v3.24.5_macOS_ARM64.zip).

1. Extract the ZIP archive.
2. Move DJ_SN Music Library Manager.app to Applications.
3. Double-click DJ_SN Music Library Manager in Applications.
4. If this is your first installation, select your music library and scan your collection. Upgrades keep your existing catalog, settings, and saved navigation memory.

The standalone application includes everything it needs to run on Apple Silicon. You can launch it without Terminal, a separate Python installation, or additional dependencies.

macOS may request permission to access external drives
and music folders.

## System Compatibility

- macOS
- Apple Silicon ARM64

## Third-Party Licenses

Third-party software notices and license documents
are included in the THIRD_PARTY_LICENSES directory.

## Project Status

Version 3.24.5 — Beta Release

Active development and testing.

## Developer

**Stergios Nikolaou**

Music Technology | Independent Software Development

Website: https://www.stergiosnikolaou.com

GitHub: https://github.com/stergiosnikol

## Copyright

Copyright (c) 2026 Stergios Nikolaou.
All rights reserved.
