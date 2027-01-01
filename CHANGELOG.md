# Changes

## 0.7.0 (2 January 2027)

**Count a night** (under *Sites & nights*)
- You look at passes drawn at random, one by one, and Listen works out how many bat passes the whole night holds, or all nights of a site together, with a range. In a test with eight evenings from Sumatra, with the marks of experts as answers, it usually took 100 to 600 answers for plus and minus 20%, and a whole site with 12,000 to 15,000 passes took about as many. It counts passes and not animals. Where only few of the passes are bats, wrong answers weigh heavily.
- The order is random and fixed, so neither you nor Listen can pick the easy ones. A pass you skip comes back later, because leaving out the hard ones would make the count wrong.
- While you count, Listen does not say what it thinks. The names on the buttons are the ones you have used most.
- Only answers to single passes count. After a label for a whole group nobody has looked at each pass, so Listen asks again. It also asks again for labels from older versions, because these did not note how a label was given.
- The results are in `report.html` and, for all bats and each kind named that night, in `night_counts.csv`.

**What the tables leave out**
- `activity.csv` has a new last column, `unchecked_not_counted`: how many passes of that site and night are left out only because Listen takes them for "not a bat", and nobody has looked. Every row of the same site and night carries the same number, so count it only once for each. Until now a night like that could read like a night without bats.
- A button to go through exactly these passes, in the order they were recorded: under *Sites & nights* and after every export.
- The first line of `report.html` says "passes that are or may be bats", because it adds up labels and Listen's own guesses.

**Put right**
- If you went back to a pass right after naming it, while Listen was still learning, its old suggestion stood there again, and Enter put that in place of your answer. Now your answer stands.
- "Not a bat", typed in Indonesian, Malay, Vietnamese, Thai or Filipino, is understood. Until now it was taken for the name of a species and counted as a bat.
- A double click on an answer no longer answers the next pass too.
- In a narrow window the page no longer sticks out to the right.
- A pass whose genus Listen is sure of is no longer taken for "not a bat" or "unknown" because the species of that genus share the votes. Rare: it did not happen once with "not a bat" in the test recordings from Sumatra.

**Linux**
- Runs on Linux computers with an Arm chip. Tested on GitHub's Arm server, not on a Raspberry Pi yet. There is no installer for Linux, see *Python users* in the read me.

## 0.6.1 (31 December 2026)

**Listening to a pass**
- A sound can be paused, started again from the beginning, and you can jump forwards and backwards in it. Before, nothing could stop it.
- It starts much quieter. Until now a clip came at almost full volume, and slowed down, the constant tone of a horseshoe bat is a shrill whistle. The volume and the speed are remembered.
- 5, 10 or 20 times slower. 20 times makes the highest calls lower.
- The sound of a pass stops when you go on to the next one.

**Put right**
- "Reviewed" shows every pass that has a label. It stayed empty until a whole group was finished, so nobody could find what they had just labelled in the quick review. The buttons there change only the passes shown.
- A recording that was read while another program was still writing it no longer counts twice. Listen notices, reads it again when it is complete, and puts your labels back on the same passes.
- One recording in the middle of a folder, replaced by another with the same name, size and date, is noticed when the survey is opened.
- A recording that a stopped scan had read, and that turned out to be one you had only moved, is counted once.
- A pass whose recording is gone keeps its picture. There was a hole instead.
- The message a survey shows when it opens is no longer half hidden behind the menu.
- "Pettersson Pettersson M500" is now "Pettersson M500".
- In the Windows taskbar Listen has its own name and picture, and starts again when you pin it there. It could show the picture of any other Python program on the computer.

## 0.6.0 (31 December 2026)

**Your work is safe now**
- Scanning again keeps your labels (until 0.5 it deleted them). Labels that find no pass, because a setting was wrong for example, are kept and tried again next time. A copy of the survey is made first.
- New recordings in a folder are found and added without touching the rest. A file that was still being copied is tried again.
- Saving can no longer destroy a survey when the computer crashes or the disk is full.
- A recording is recognised by its sound. Moved or renamed, it keeps its passes, labels and notes, also when another program has written into the file. A new memory card with the same file names gets none of the old labels: its recordings are read as new ones, and Listen says so. A folder that is spelled differently (river, River) or a survey made on a Mac is still the same survey.
- A damaged file can no longer lock a survey, and when a scan fails, the saved survey stays open.
- A file that another program was using is tried again the next time. A full disk stops the scan and costs nothing.
- A scan that was stopped or crashed goes on where it was. There is a Stop button, a progress bar and the time left.
- The same survey cannot be open in two windows, where one would overwrite the other.
- Labels given just before the window is closed are saved. The last ones could be lost while Listen was still learning.

**Measurements corrected.** If you measured calls with an older version, scan again. Listen reminds you when you open such a survey:
- 192 kHz recordings: frequencies could be read from a mirror image above 96 kHz.
- Echoes were counted as calls. In our field recordings a bat pass typically showed twice as many calls as it does now, and they looked far too short. If you use call counts, durations or intervals from older versions, scan again.
- Recordings with stretches of digital silence, as trigger recorders write them, lost all their passes.
- Bats that call most of the time (horseshoe bats close to the microphone) lost their constant tone.
- `peak_khz` in `passes.csv` is now the peak frequency of the measured calls. It was a rough value from the search for passes.
- Bats with a constant tone: the characteristic frequency is now that tone. Before, it could come from the sweep after it. Horseshoe bats whose call rises into its tone are no longer taken for vesper bats (constant tone recognised in 316 of 336 library recordings, 246 in version 0.5; horseshoe bats 156 of 160, 91 before).

**New**
- Recordings that were saved slowed down are noticed by themselves when the file says so. Listen now reads the notes of Wildlife Acoustics recorders and of Kaleidoscope too, with time, device and position. We had fallen into that trap ourselves.
- FLAC files, all channels of a recording, whole-night files. Files that could not be read are listed, with the reason, in the app and in the report.
- "Not a bat": left out of `activity.csv`, `occurrences.csv` and the counts in the report, and learned. In `passes.csv`, `calls.csv` and the Whombat files such passes stay, marked "Not a bat".
- A bat you have already named in a survey counts as three times as likely as one you have not, so it is offered first more often. One of the three buttons is kept for a bat you have not named there yet ([batlab](https://github.com/WildWard/batlab), Tests 22 and 23).
- Clear calls come first in the review. Insects, rain and bats far away wait at the end.
- Undo (Ctrl+Z), clearer group labelling, one click to agree with a group's suggestion.
- `activity.csv`: passes per site, night and species with the recording effort. Results now go to a visible folder, `WildWard results`.
- A wrong time-expansion setting can be corrected. Real-time files in a survey set to 10x are now read in real time, so both kinds can lie in one folder. Before, they gave wrong numbers that looked right.
- Detector clocks on UTC can be shifted to local time. Listen says so when a survey has such recordings. Recorders in the same survey whose files say that they ran on local time stay as they are. Files that do not say which clock they used are shifted too.
- The review screens in Indonesian, Malay, Vietnamese, Thai and Filipino, which had been missing.
- Scans keep their speed when the window is in the background (Windows).
- The installer tries the app out and only then says it is done. It works for user names in any letters, repairs an app folder that was moved, and says when the Microsoft Visual C++ runtime is missing.
- The window remembers your language and whether passes play by themselves, and opens at full size on small screens. When Microsoft's WebView2 is missing, Listen says so instead of showing an empty window.
- Listen says when the disk with your reference library is not connected.
- A new look, and optional second opinion from BSG-BAT for European bats.

**Fixed**
- A pass without a clean call (insects, rain, a bat far away) no longer gets a species suggestion. Until 0.5 it could say "85%" to a strip of hiss. The best guesses are still there as small buttons.
- Dates: the day a file was copied is no longer taken for the night of a recording. `occurrences.csv` leaves the date empty, `activity.csv` calls such nights "unknown", and `passes.csv` marks such a time with "file date". When you rename a recording and put the date into its name, that date counts.
- A site is the folder that says where, not when: `October/River/2026-10-24` is the site River, `Danum/Transect 1/Night 2` is Danum / Transect 1. One detector used at two places counts as two sites when the recordings are in two folders.
- `occurrences.csv` only takes scientific names of bats. Labels it leaves out are listed when you export.
- A genus is called `Myotis sp.` in the tables and the report, whether a person or Listen named it. In `occurrences.csv` it is `Myotis` with the rank genus, as Darwin Core wants it. When only the genus is sure, "Agree" saves the genus. It used to save a species.
- The hours you add to a detector's clock now count in every export. When you have taken a name back, press *GUANO copies* again: that removes the copy with the old name. A copy moves along with its recording. In `passes.csv`, `cluster` is now `group` and has the number you see on the screen.
- In the review, Enter and Space press the button that has the focus, a key held down gives one label, and a name you have typed is never replaced by the suggestion. The shortcuts work with a Thai keyboard too.
- Other web pages can no longer send commands to the running app.
- An export with one file open in Excel writes the others and says which one to close.

**Corrected in the texts.** The app and this page said that confidence ran high "on a real survey night". That night was a set of 48 library recordings with night-time file names. Listen had not been tested on a real night at that point. The app now also says that a shown confidence is probably too high at a new place. The report and `occurrences.csv` called every label checked by an expert. Listen cannot know who uses it, so they now say "reviewed by a person" and "reviewed by the user of WildWard Listen".

## 0.5.0 (November 2026)
GUANO copies, Whombat export, frequency check, species list for Hungary.

## 0.4.0 and before (October 2026)
First versions.
