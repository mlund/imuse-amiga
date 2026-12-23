# imuse-amiga

Play the Amiga music of LucasArts' iMUSE adventures in [UADE](https://zakalwe.fi/uade/)
or DeliTracker or [uade-rs](https://github.com/mlund/uade-rs).
`mkcust.py` reads your game disks and writes a single `CUST.` module played by the original music code.

## Supported games

| Game | Release | Subsongs |
|---|---|---|
| Monkey Island 2: LeChuck's Revenge | English (SPS 0020) | 84 |
| Indiana Jones and the Fate of Atlantis | English 1.06 (SPS 0851), French (SPS 1639) | 36 |

Other releases are currently refused.

## Usage

You need a copy of the game and Python 3.10 or newer, or
[uv](https://docs.astral.sh/uv/).

```sh
python3 mkcust.py "Monkey Island 2.zip" CUST.MonkeyIsland2   # or: uv run mkcust.py ...
uade123 CUST.MonkeyIsland2
```

The source can be

- the SPS zip,
- a folder with its 11 `.ipf` disk images, or
- a folder with the game's files (`monkey2`, `monkey2.000`, `amiga1.ims`, ...).

The script lists the subsongs with the room each belongs to. Playback starts with the
title music. *Variations* are parts the game switches to during play.

## Good to know

- Keep the `CUST.` prefix; players use it to identify the format.
- Some songs start with silence or contain a beep. The beep stands in for
  instruments missing from the game disks.
- Tested in UADE and UADE-RS, not yet in DeliTracker on a real Amiga.

## Development

The extraction script was developed using [Ghidra](https://github.com/NationalSecurityAgency/ghidra)
and Claude Opus 5.6, working on floppy flux files of the original games.
For static analysis and formatting, `ruff` is enabled via `uv`:

```sh
uv run ruff format
uv run ruff check
```

## License

[MIT](LICENSE) for the script. Output files contain music and code that belong to LucasArts.
