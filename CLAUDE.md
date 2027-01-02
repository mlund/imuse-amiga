# Ripping Amiga game music

Scripts in `src/mk*.py` turn the owner's own game disks into files that UADE plays.
Aim for music that isn't from a tracker and isn't archived yet.

## Places

- `~/syncthing/amiga`: the disks, as SPS zips. Read only.
- `~/syncthing/amiga/missing-music-list`: what is still to do. `missing_candidates.csv` and
  `.md` lose a row, and `all_disk_titles.csv` changes one, for each game ripped. Back them
  up first. Leave `top_ranked.*` and `incomplete.csv` alone.
  `disk_analysis.csv` says how the tracks of unusual disks are read, and what was found.
- `rips/`: output, ignored by git.
- `src/games.json`: what is known about each game. `author` made the music for the Amiga;
  `composer` wrote the tunes, if that was somebody else. An unknown author is `null`.

## Shared code: look here before writing your own

| Module | For |
|---|---|
| `amigadisk.py` | zip to disk images to files; names come out in lower case |
| `amigahunk.py` | load a program, assemble a module |
| `custom.py` | the frame of a DeliTracker custom module; `add_parts` makes code for a fixed place run anywhere |
| `steps.py` | games whose player needs the system: work out the notes, play them as steps |
| `smus.py`, `sonix.py`, `musicstudio.py` | score formats that many games share |
| `pdos.py` | disks in the encrypted PDOS format |
| `bytekiller.py`, `imploder.py`, `packice.py`, `propack.py`, `crunchmania.py`, `bolt.py`, `powerpacker.py`, `lazpack.py`, `packfire.py`, `silmarils.py`, `gpack.py` | packers |

## Tools: for finding and checking

| Tool | For |
|---|---|
| `tools/unpack.py`, `triage.py` | a game's files, and which of them may have music |
| `tools/peek.py`, `disasm.py` | read them. Offsets in a program count without its header |
| `tools/emulate.py` | run the game's own code and record what it has the sound chip do |
| `tools/watch.py` | play a disk in the Copperline emulator; records the sound chip and the memory. `--aga` for AGA games |
| `tools/compare.py` | compare that, or the steps for `steps.py`, with what UADE plays |
| `ancient` (Homebrew) | unpack most packers, to check ours against |
| `tools/rebuild.py` | build the rips again after a change to shared code |
| `tools/merge.py` | put an agent's handoff into the README, `games.json` and the lists |

## Steps for one game

1. **Find the music.** A file called "music" is often one long recording, or a packed
   tracker module. Look for a score, instruments and a player.
   If a disk can't be read, see "WHDLoad" below.
2. **Check that it's new.** Search Modland by title and composer, without cutting the
   output. A name that matches may
   be another tune, and one that doesn't is no proof.
3. **Choose how.** In this order: copy a file UADE knows; run the game's own player in a
   custom module; or use `steps.py`.
4. **Write the script**, close to the nearest existing one. Check the input with a CRC and
   raise `GameError` for anything else.
5. **Verify**, see below.
6. **Document**: a row and a section in `README.md`, an entry in `games.json`, and the
   missing list.
7. **Ask** before each commit and push.

## WHDLoad

Its installers copy a game from the same disks, so somebody has already worked out how to
read them. Look here before you work out a track format or a packer yourself.

- The page is `https://www.whdload.de/games/NAME`. Unpack the `.lha` with `7zz x`.
- Many have a `Source` folder. The imager (`*Imager*.s`, `*RawDIC*`) gives the track format,
  the checksum and the list of files. The slave (`*.s`) often has the unpackers, and the
  places where it patches the player.
- It may be for another release: check the sizes and the checksums against our disk.
- Write our own code from it, and name its author in the script and the README.
  `mkrobozone.py` is an example.

## Verify

- Run the game's code in unicorn and compare every note with the module: pitch, length,
  volume, time, and where the song ends.
- Compare with what UADE sends to the sound chip: `uade123 --write-audio=FILE`.
- Comparing the script with your own reading of the disassembly proves little. Say so if
  that's all there is.
- Play every subsong. Build twice and compare.
- Report what was not checked. Nobody has listened unless the owner says so.

## Rules learnt the hard way

- Keep the game's quirks, even wrong notes. Offer a corrected version as extra subsongs in
  the same module, after the originals.
- Games that share a format may play it differently. Run each one's own code.
- In a program without relocations, data can look like an address. Know where code ends.
- Subsong 1 is a proper tune, not a drum or a jingle, and starts at once. A silent opening
  looks like a broken rip.
- In `steps.py`, timer value 1 marks the end of a song.
- Credits come from the game or its manual, with the source in `author_source`. Don't guess.
  A credit for another computer's version goes in `composer`, not `author`.
- Files from disks are untrusted: read them with `python3 -I`, and keep scripts elsewhere.
- Send long output to a file and read a part. Disassembled data runs to megabytes.

## Style

- `ruff format` and `ruff check` are clean, but for the old UP038 in `gameinfo.py`.
- Docs say why, not what. Brief, little jargon. Commit messages too; no co-author lines.

## Agents and models

Use a cheaper model where a check can show that the work is right.

| Work | Model |
|---|---|
| Unpack disks, list files, search Modland, run builds and UADE checks | Haiku |
| A game in a format a script already covers; README, `games.json`, missing list | Sonnet |
| Unknown formats, encrypted programs, new players, notes that don't match | Opus |

- One agent per game or family, at most three at a time.
- Name in the brief: the zip, the closest script, what is already known, and the check
  that must pass.
- Agents only add new files in `src/`, and build outside `rips/`. The main session edits
  shared files, so that agents don't collide.
- They don't commit, push or edit the missing list.
- They report counts from the checks, with the commands. Rerun the checks yourself before
  you accept a result.
- If a Haiku or Sonnet agent is stuck after two attempts, move the game up a model with its
  notes. Don't let it loosen the check.
