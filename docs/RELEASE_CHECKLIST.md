# Release Checklist

Follow this for every release, top to bottom. Commands live in [`installer/README.md`](../installer/README.md); this page is the order and the checks.

Copy the list into the release PR or the milestone, and tick it off there.

## 1. Before tagging

- [ ] The milestone's issues are closed, or the leftovers are moved to the next milestone
- [ ] `main` is up to date locally; no uncommitted changes
- [ ] Version bumped **in the same PR** (CI fails if they differ):
  - `app/version.py` → `VERSION = "x.y.z"`
  - `installer/setup.iss` → `#define MyAppVersion "x.y.z"`
- [ ] `docs/BRIEF.md` header updated (version + date); BRIEF.md and ARCHITECTURE.md describe what ships
- [ ] CI is green on `main`: ruff, pytest, `node --test tests/js`, UI screenshots
- [ ] UI screenshots (CI artifact or `python tests/ui/screenshots.py`) looked through in en and cs
- [ ] Real-hardware pass from #124 done on the release candidate (tray, recording with real devices, Open note in Obsidian, …)

## 2. Build

- [ ] `pyinstaller installer/build.spec`
- [ ] Smoke test `dist\FuseMark\FuseMark.exe` with ffmpeg copied next to it: the window opens, a short recording works, no DLL errors in the log. Close your dev instance first (single-instance mutex, port 5000).
- [ ] **Delete `ffmpeg.exe` and `ffprobe.exe` from `dist\FuseMark\` again.** `setup.iss` bundles `installer\ffmpeg\` separately; leftover copies get bundled twice (happened in v1.0.0, nearly again in v1.0.2).
- [ ] `iscc installer\setup.iss` → `installer\Output\FuseMarkSetup.exe`
- [ ] **Compare the installer size with the previous release** (`gh release view <previous-tag> --json assets`). An unexplained jump means something was bundled twice.
- [ ] Code signing: not yet, releases ship unsigned until #105

## 3. Publish

- [ ] `git tag vx.y.z && git push origin vx.y.z`
- [ ] The release workflow passed (tag matches `version.py`, pytest, PyInstaller build)
- [ ] GitHub release created with the installer attached
- [ ] Release notes written from the milestone, grouped by theme, with issue numbers (see v1.1.0 for the format)
- [ ] Install over the previous version: the app starts, existing jobs/config/glossary are kept
- [ ] Update banner: an install of the previous version shows the new release (Settings → Check now)
- [ ] Milestone closed
- [ ] Website (`site/`): if the UI changed visibly, refresh the screenshots in `site/img/` from `tests/ui/screenshots.py` (crop out local paths); check the feature list, FAQ and cost table still match BRIEF. The download button needs no change (`releases/latest`).

## 4. After

- [ ] CLAUDE.md "Current Status" updated (release, date, test count, anything the maintainer still has to do)
- [ ] Local `build\`, `dist\`, `installer\Output\` deleted
- [ ] Merged release branches deleted (local and remote)
