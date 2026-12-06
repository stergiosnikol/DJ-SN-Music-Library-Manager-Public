# Changelog

## 3.24.2 — 2026-12-06

- Added Smart Search Engine. Searches use Unicode case folding, ignore Greek and Latin accents, normalize whitespace, and accept partial filenames with or without file extensions.
- Search combines indexed matches with a background walk of the mounted library. Enter runs Find, newer searches supersede unfinished requests, and identical filenames at different paths stay separate.
- Retained the 2,000-result display limit and the total matching count.
- Distinguished the indexed in-library count from total stored rows. Search keeps playback and Auto Play Next running.

## 3.24.1

- Back and Forward select and reveal the playing or paused track when its full path is present in the destination folder.
- Active-track focus leaves playback and the remembered manual folder view intact. Folders without the active track restore their saved selection and scroll.

## 3.24.0 (included in v3.24.1)

- Added Forward beside Back, with browser-style folder history and disabled buttons when there is no corresponding history.
- The folder browser restores the last selected track and scroll position. Folder views and track bookmarks survive an app restart.
- Explicit playback resumes from the saved position. Browsing and restoring a folder leave active playback and Auto Play Next intact.
- Memory is saved locally in a separate file. Existing catalogs and settings are compatible.

## 3.23.0 — 2026-12-05

- Clicking the playback progress bar now seeks immediately and updates the elapsed time and progress indicator during playback or pause. Dragging still previews a position and seeks on release.
- Space now starts the selected track on the first press, pauses or resumes the current track, and starts a different track when the selection changes. Search and text fields retain normal Space input.
