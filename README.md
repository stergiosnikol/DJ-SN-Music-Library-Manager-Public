# DJ_SN Music Library Manager

### v3.20 Public Edition | macOS

A Python-based desktop application designed for DJs,
music producers and audio professionals to organize,
search, manage and play large music collections.

An independent, AI-assisted software engineering project
built around real-world professional audio workflows.

## Key Features

- Configurable music library location
- Persistent application settings
- Music library scanning and indexing
- SQLite database integration
- Advanced music search
- Native macOS audio playback
- Audio metadata extraction
- Playlist creation and management
- CSV and M3U8 export
- Playlist and audio ZIP export
- Drag-and-drop functionality
- Multithreaded background processing
- External storage support
- Graphical user interface

## Desktop and Mobile Integration

The desktop application integrates with a companion
Flutter-based iOS music player through portable
playlist ZIP archives.

Workflow:

1. Create a playlist on macOS.
2. Export the playlist and audio files as a ZIP archive.
3. Transfer the archive through iCloud Drive.
4. Import the archive into the iOS companion application.
5. Play the imported music offline.

This end-to-end workflow has been successfully tested
on a Mac mini M4 Pro and an iPhone 15 Pro Max.

## Technologies Used

### Desktop Application

- Python
- Tkinter
- SQLite
- AVFoundation
- PyObjC
- Mutagen
- TkinterDnD2

### Companion Mobile Application

- Flutter
- Dart
- iOS native integration
- Local audio storage
- ZIP archive processing

### Development Tools

- Git and GitHub
- Terminal
- AI-assisted development tools

## Software Architecture

The desktop application combines a graphical interface,
local database management, native audio playback,
persistent configuration and background file operations.

Portable ZIP archives enable file-based interoperability
between the desktop and mobile applications.

## System Requirements

- macOS
- Python 3.15 (tested development environment)
- Tkinter
- Required Python dependencies

## Installation

Create a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install dependencies:

```bash
python3 -m pip install -r requirements.txt
```

Launch the application:

```bash
python3 dj_sn_manager_v3_20.py
```

Use Set Music Library to select your music collection.

## Testing and Validation

Successfully tested workflows include:

- Music library selection
- Persistent library configuration
- Music scanning and searching
- Audio playback controls
- Playlist ZIP export
- iCloud file transfer
- iOS playlist import
- Offline mobile audio playback

Additional release validation is ongoing.

## Project Status

Version: 3.20 Public Edition

Active development and release preparation.

The desktop application currently targets macOS.
The companion iOS application is a separate project
and is not included in this repository.

## Development Approach

- AI-assisted software development
- Iterative development and debugging
- Real-world workflow optimization
- Functional testing
- Technical troubleshooting
- Continuous improvement

## Future Roadmap

- Automated software testing
- Performance optimization
- Windows compatibility
- Improved desktop and mobile integration
- iOS TestFlight distribution

## Developer

**Stergios Nikolaou**

Independent Software Projects | Customer Experience |
Music Technology | AI-Assisted Development

- Website: https://www.stergiosnikolaou.com
- GitHub: https://github.com/stergiosnikol

## Copyright

Copyright (c) 2026 Stergios Nikolaou.
All rights reserved.

## Application Screenshots

### Main Interface

![Main Interface](main-interface.png)

### Music Playback

![Music Playback](music-playback.png)

