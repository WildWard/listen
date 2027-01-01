# WildWard Listen

**A free, offline app for going through bat recordings, that learns your bats from you.** By [WildWard](https://wildward.github.io). For Windows, open source (MIT), in English, Bahasa Indonesia, Bahasa Melayu, Tiếng Việt, ไทย, Filipino and Magyar.

![Quick review in WildWard Listen: a spectrogram of bat calls, the suggested species below it, and one button to confirm](docs/quick-review.jpg)

*Quick review of a horseshoe bat from southern Vietnam. The suggestion, Rhinolophus affinis, is right. In the five recordings from there that we measured, the species calls at 81 to 82 kHz. The library of this demo holds it only from Malaysia, at about 73 kHz (the marks on the right). Recording by Neil M. Furey (ChiroVox A005152), CC BY 4.0.*

Point it at a folder of recordings. It finds the bat passes, measures every call, puts passes that sound alike together and suggests a species. **You decide.** Every answer teaches it, on your computer and nowhere else. To see the idea first, [teach a program five bats](https://wildward.github.io/try.html) in your browser.

**What it is not:** a ready-made identifier. Listen comes without a species model and knows no species at first. You teach it, see [your first survey](#your-first-survey). Why there is no ready-made model for Southeast Asia is explained [below](#why-no-ready-made-species-model).

## What it does

**Find and measure**
- Reads WAV and FLAC, real time (192 kHz and up) or time-expanded, one or more microphones, short triggered files or whole nights. Files that were saved slowed down are noticed when they say so themselves (GUANO, Echo Meter, Song Meter, Kaleidoscope). Zero-crossing files and the compressed formats of detector makers are not read.
- Tried with files from Pettersson D500X, D1000X, M500 and M500-384, Echo Meter EM3+ and Echo Meter Touch 2 Pro. AudioMoth and other full-spectrum detectors should work too, but we have not had an AudioMoth file to try with this version.
- Measures every call the way ecologists do: start, end, peak and characteristic frequency, duration, bandwidth, slope, shape (CF, CF-FM, FM, QCF).
- Says the sound type before you label anything, for example "short constant tone, about 118 kHz, typical of leaf-nosed bats". A starting point, never an identification.

**Review**
- Quick review: one pass at a time, keyboard first. Enter to agree, the number keys for the runners-up, `N` for a bat you don't have in your library, `X` for "not a bat", Ctrl+Z to undo.
- Every pass can be heard 5, 10 or 20 times slower, with pause, a jump to any place and a volume that starts low. 20 times brings the highest calls down to where they are easier on the ears.
- Group review: label many similar passes at once.
- Count a night: look at a few hundred passes drawn at random, and Listen works out how many bat passes the whole night holds, with a range.
- When it is not sure of the species but is of the genus, it says the genus.
- It checks itself: after ten labels it shows how often its suggestions matched yours in this survey.
- Notes when something is odd: a constant tone at a frequency none of your species use, a suggestion that does not fit the measured frequency, or a species that is not on the list for your region. The only list so far is a first draft for Hungary. If you can check one for your country, please send it.

**Keep your work safe**
- Every label is saved at once, with the copy before it kept.
- A scan can be stopped, or crash, and goes on where it was.
- New recordings in the folder are found by themselves. Scanning everything again keeps your labels, also after you have moved or renamed recordings.
- Your recordings are never changed.

**Take away**, all in a folder called `WildWard results` next to your recordings
- `report.html`: the survey on one page.
- `activity.csv`: passes per site, night and species, next to the minutes recorded, including nights without bats. Passes you marked "not a bat" are left out, and so are those that only Listen takes for it. The last column says how many of these nobody has checked. Look through them before you call a night empty. On test evenings from Sumatra roughly one in ten bat passes was among them after 100 answers of which half were bats, two in ten when a quarter were, three in ten after 30 times "not a bat" and only 10 bats, and about half after 10 times "not a bat" and 3 bats. The fewer bats among your answers, the more are lost, so name at least as many as you mark "not a bat". The button for that is under *Sites & nights* and after every export. In `passes.csv` they are the rows with species "Not a bat" and reviewed "no".
- `night_counts.csv`: bat passes of a night or of all nights of a site, with a 95% range, where you have counted them (*Count a night* under *Sites & nights*, from 100 answers on). These are passes Listen has found, and not animals. The range holds chance and nothing else: where only few of the passes are bats, a few wrong answers make the count far too high. A kind that is not in the table can still have been there. The suggested passes in `activity.csv` have no range, so nobody can tell how far off they are on a given night. Counting was tested on eight evenings from Sumatra, with the marks of experts as answers (Test 35 in [batlab](https://github.com/WildWard/batlab)). No person has counted a real night with it yet.
  - To compare nights of a detector that recorded all the time, divide by the recorded minutes next to them. Triggered files are only as long as there was something to hear, so their minutes grow with the passes: there compare nights with the same hours and settings as they are.
- `passes.csv` and `calls.csv`: every pass, and the first 60 measured calls of each.
- `occurrences.csv`: Darwin Core, the format GBIF uses. Only passes a person has identified. Check it before you publish it.
- In Excel, open the tables with *Data, From Text/CSV*: delimiter comma, and a region with a decimal point, such as English (United States). On computers with a decimal comma, a double-click puts everything into one column. Every export writes the files anew, so save your own changes under another name.
- Two files for [Whombat](https://mbsantiago.github.io/whombat/). They load in the `soundevent` library it is built on; not yet tried in Whombat itself.
- If you want: copies of the identified WAV recordings (not of FLAC files) with the species written inside as [GUANO](https://github.com/riggsd/guano-spec) metadata.

## Install on Windows

1. Download **[WildWard-Listen.zip](https://github.com/WildWard/listen/releases/latest/download/WildWard-Listen.zip)** and unzip it somewhere permanent that is not synced to the cloud, for example `C:\WildWard Listen`.
2. Double-click **`Install WildWard Listen.bat`**. It sets up its own Python inside that folder, puts the sound model into your user folder and tries everything out on a test recording at the end. No admin rights. It needs internet once (about 1 GB) and 5 to 15 minutes.
3. Double-click **WildWard Listen** on your desktop. From then on it works without internet.

If you move the folder later, double-click `Install WildWard Listen.bat` once more. That repairs it, also without internet.

**To update**, close Listen and unzip the new version. Open the folder *WildWard Listen* inside, select everything in it, and copy it into the folder where your old `Install WildWard Listen.bat` lies (after a ZIP from GitHub that is a folder like `listen-main` or `listen-0.6.1`). Windows has to ask whether to replace files: say yes. If it does not ask, it is the wrong folder. Then double-click `Install WildWard Listen.bat` there once more. The start page shows the version. Your surveys lie next to your recordings and stay as they are.

Windows may warn that it does not know the publisher, because the app is not signed. If your computer runs *Smart App Control*, it can block the installation completely.

To remove it, delete the folder, the desktop shortcut, and in your user folder `.cache\kagglehub\models\google\bird-vocalization-classifier` (the sound model, about 400 MB) and whatever starts with `.wildward-listen` (a small log, and about 30 MB of the window's own files with your settings).

**Mac** (M1 or newer): right-click `install-mac.command`, choose **Open**, then start `WildWard Listen.command`. The installer and its self-test run through on GitHub's test Mac with Apple silicon. We don't know of anybody yet who has worked with Listen on a Mac.

**Python users** (3.12):

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python run.py
```

On Mac and Linux it is `.venv/bin/python` instead of `.venv/Scripts/python`.

`python -m listen.selftest` checks the installation, `python run.py --help` lists the options, `python tests/test_scan.py` runs the main tests.

## Your first survey

**The scan** takes roughly a second for every pass it finds, so about an hour for an evening with 3,000 passes. That is on our laptop (an Intel i7 of 2023, nothing else running), older ones need longer. You can stop it and go on later.

**One folder for each place**, for example `Danum\Transect 1\2026-10-24`. Open the folder that holds the places, here `Danum`. The sites are named after the folders inside it, without dates, nights and memory cards. If you open `Transect 1` itself, the site stays empty. When a recording holds the serial number of the detector, the number is part of the site, so two detectors in one folder are two sites.

**The first suggestions** come once Listen knows two species. Name passes of two species yourself, or click *Reference library* and give it a folder of calls you have identified. It shows percentages once it knows five species.

A **reference library** is a folder with one sub-folder per species, named as the species should appear: `My calls\Hipposideros larvatus\*.wav`. If a species' files are time-expanded and do not say so themselves, put a text file `te.txt` with `10` or `16` in its folder.

**Listen learns for each survey.** For the next one, choose your reference library again. To use what you have named here, copy those recordings into it, one folder per species.

## How well does it work?

The table comes from library recordings: short, clean and identified, nearly all of caught bats. Expect less on a real night. The first real evenings are below it.

| Test | Result |
|---|---|
| Places it knows (47 species, at most 15 recordings each) | **82%** right species, 92% right genus. On recordings from another day than the ones it learned from: 75% and 90% |
| New places, 5 km or more from every place it learned from (38 of those species could be tested) | **45%** right species, **81%** right genus. Guessing would give 2% for the species, always naming the commonest genus 31%. |
| With a bigger library, 416 more recordings from Vietnam. The test recordings are others than in the row above, so this is not a step up from 45% | All new places: **54%** right species, 87% right genus (899 recordings, 44 places). In Vietnam 61% and 90%, in Malaysia and Indonesia 32% and 77%. On the same recordings as in the row above the score rose by 3 points, but the range over places (-3 to +12) includes zero, so by our own rule it does not count as a gain |
| A new place where **you have named three recordings of each species** (44 species, 11 places) | **82%** right at the first try, **94%** among the three it offers. After one recording of each: 69% and 88%. After three, on recordings from another day: 75% and 91% |
| The same, for bats you have not named there yet | 18% and 50%. Listen to every pass before you confirm |
| Bats flying free (28 recordings), after training mostly on caught bats: in flight tents, on release, in the hand | **4%** right species. Build your library from the way you survey |
| Horseshoe, leaf-nosed and trident bats whose constant tone is recognised | **316 of 336** recordings (horseshoe bats 156 of 160); 4 of 236 other bats are taken for one. The rule was made on these same recordings |

**First real evenings:** 45 hours from three sites in one oil palm plantation in Jambi, Sumatra, at least 600 m apart, recorded by Kevin Darras and colleagues ([2021](https://doi.org/10.1002/ece3.8356), CC BY).
- Listen found **97%** of the 3,357 clear bat passes that experts had marked, at the right frequency. That is easier than it sounds: Listen marks so much that a mark put down at random would count as found in 61% of the cases. More than half of all the passes it finds there carry no mark. An AI, not a bat expert, looked at pictures of 100 of those: 82 are insects or noise, 14 look like bats nobody marked, 4 are unclear.
- After ten named passes of each kind from two sites it sorted the third site right in **70%** of the cases. A plain rule on the call frequency does that just as well (73%).
- After 25 answers it ranks a bat above something else in **88%** of the cases, the best simple rule in 82%.

How these were measured, and what failed: [batlab](https://github.com/WildWard/batlab), the public log of our tests. Only the constant tones are not in it yet. They are our own count on the 572 library recordings under 12 MB; a recording counts when at least half of its passes show the tone.

**Known limits**
- It cannot tell that a bat is missing from your library, except sometimes by its frequency. It then names the closest species it knows.
- A shown confidence is not a guarantee. On another set of 48 library recordings, most of them from places the library already held, "80% sure" was right about 60% of the time.
- A constant tone just below the highest frequency a file can hold is read too low or not found at all: above 91 kHz in a 192 kHz file, above 119 kHz at 250 kHz, above 122 kHz at 256 kHz. A bat at 92 kHz in a 192 kHz file shows as 90.8 kHz when it is loud, and not at all when it is faint. Record at 384 kHz or more where such bats live.
- Two bats in the same pass get one label. Passes longer than 5 seconds are cut at the longest pause near their middle.

## Why no ready-made species model

The largest open library of bat calls we know, also for Southeast Asia, is [ChiroVox](https://www.chirovox.org). Most of its recordings may not be passed on in changed form or used commercially (CC BY-NC-ND), so we will not hand out a model trained on them unless the people who made the recordings agree. If you hold recordings and would like to help build one that everybody may use, please write to us.

For **Europe** there is a free classifier, [BSG-BAT](https://doi.org/10.5281/zenodo.15495676) from the University of Helsinki (CC BY 4.0). If you download it and install PyTorch into Listen's environment, Listen can show its answer next to yours. It never changes a suggestion or a label.

## Your data stays yours

Everything runs on your computer. No account, no upload, no tracking. After the installation Listen itself never goes online, and it refuses requests from web pages. The window it opens is Microsoft's WebView2, a part of Windows, which may look for its own updates like the Edge browser does.

## Who makes this

One person, Antal Kiss, a developer and not a bat biologist, with AI coding assistants. No bat specialist has reviewed the results yet. If Listen names a bat wrongly on your recordings, or something is hard to use, please [open an issue](https://github.com/WildWard/listen/issues) or write to **wildward.org@gmail.com**. That is the most useful thing you can send. The translations are first drafts, corrections are welcome.

## Licence and credits

MIT licence. [Perch 2.0](https://www.kaggle.com/models/google/bird-vocalization-classifier) by Google DeepMind (downloaded by the installer, not included). Using a bird model on slowed-down bat calls is not our idea: [BattyBirdNET](https://github.com/rdz-oss/BattyBirdNET-Analyzer) did something similar before. The network definition of BSG-BAT is copied into `listen/second_opinion.py` (bsg-bat team, University of Helsinki, CC BY 4.0). Test recordings: Görföl T. et al. (2022) *ChiroVox: a public library of bat calls*, PeerJ 10:e12445, used for non-commercial research and not redistributed, except short pieces of 40 open ones (Neil M. Furey, CC BY 4.0) on the [try-it page](https://wildward.github.io/try.html). First real evenings: recordings by Kevin Darras, identifications by Ellena Yusti, Ilham and Kevin Darras, checked by Joe Chun-Chia Huang (Darras et al. 2021, ecoSound-web collection 34, CC BY). List of bat genera: Simmons N.B. & Cirranello A.L. (2026), [Bat Species of the World](https://batnames.org), version 1.11. Fonts: Outfit, Figtree, Newsreader (SIL Open Font License).

What changed between versions: [CHANGELOG.md](CHANGELOG.md).
