# Changes

## 0.6.0 (30 December 2026)

**Your work is safe now**
- Scanning again keeps your labels (until 0.5 it deleted them). Labels that find no pass, because a setting was wrong for example, are kept and tried again next time. A copy of the survey is made first.
- New recordings in a folder are found and added without touching the rest. A file that was still being copied is tried again.
- Saving can no longer destroy a survey when the computer crashes or the disk is full.
- A scan that was stopped or crashed goes on where it was. There is a Stop button, a progress bar and the time left.
- The same survey cannot be open in two windows, where one would overwrite the other.

**Measurements corrected.** If you measured calls with an older version, scan again:
- 192 kHz recordings: frequencies could be read from a mirror image above 96 kHz.
- Bats that call most of the time (horseshoe bats close to the microphone) lost their constant tone.
- Bats with a constant tone: the characteristic frequency is now that tone. Before, it could come from the sweep after it. Horseshoe bats whose call rises into its tone are no longer taken for vesper bats (constant tone recognised in 316 of 336 library recordings, 248 in version 0.5; horseshoe bats 157 of 160, 92 before).

**New**
- FLAC files, all channels of a recording, whole-night files. Files that could not be read are listed, with the reason, in the app and in the report.
- "Not a bat": left out of all counts and exports, and learned.
- Undo (Ctrl+Z), clearer group labelling, one click to agree with a group's suggestion.
- `activity.csv`: passes per site, night and species with the recording effort. Results now go to a visible folder, `WildWard results`.
- A wrong time-expansion setting can be corrected. Detector clocks on UTC can be shifted to local time.
- The review screens in Indonesian, Malay, Vietnamese, Thai and Filipino, which had been missing.
- Scans keep their speed when the window is in the background (Windows).
- The installer tries the app out and only then says it is done.
- A new look, and optional second opinion from BSG-BAT for European bats.

**Fixed**
- A pass without a clean call (insects, rain, a bat far away) no longer gets a species suggestion. Until 0.5 it could say "85%" to a strip of hiss. The best guesses are still there as small buttons.
- Dates: the day a file was copied is no longer exported as the day a bat was recorded. In `activity.csv` such nights are called "unknown".
- One detector used at two places counts as two sites when the recordings are in two sub-folders.
- `occurrences.csv` only takes labels written like a scientific name. In `passes.csv`, `cluster` is now `group` and has the number you see on the screen.
- Other web pages can no longer send commands to the running app.
- An export with one file open in Excel writes the others and says which one to close.

**Corrected in the texts.** The app and this page said that confidence ran high "on a real survey night". That night was a set of 48 library recordings with night-time file names. Listen had not been tested on a real night at that point. The app now also says that a shown confidence is probably too high at a new place. The report and `occurrences.csv` called every label checked by an expert. Listen cannot know who uses it, so they now say "reviewed by a person" and "reviewed by the user of WildWard Listen".

## 0.5.0 (November 2026)
GUANO copies, Whombat export, frequency check, species list for Hungary.

## 0.4.0 and before (October 2026)
First versions.
