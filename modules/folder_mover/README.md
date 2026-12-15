<!-- version: 0.2.0 -->
# psmover (module `folder_mover`)

Resumable, SHA-256 verified mover of folders between drives, one top-level folder at a time. A source file is
deleted only after its copy is verified. Python 3.10+ (`file_utils` for I/O rate limiting).

## Install

Installed like the other modules: the repo setup (`modules/setup.py`) finds `pyproject.toml` here and runs
`pip install -e .`, which creates the `psmover` command. By hand: `pip install -e modules/folder_mover`.
Without installing: `py -m ps_mover ...` from this folder.

## Use

```
psmover run -k video -s D:\Pictures\Saved\tmpvids\stars -d B:\stars -W 2 -A -e mp4 -e mkv
psmover run -k manga -s B:\Hent\tmphent3 -d B:\manga\tmphent3
psmover analyze | status | report | verify | reset
psmover kinds                      # list the profiles
```
Every command has its own help (`psmover run -h`). Every option has a short and a long form. The first `run`
analyses the source; settings (`-s -d -D -P -Q -k` and the `-e` types) are saved in the work folder and reused when left out.

## Kinds: profiles for any "same layout on both sides" job

A kind says how one sort of collection is moved. It fits any job where the source and destination have the same
folder structure, each top-level folder is moved as a unit, and a path may already exist on the destination.

| kind | layout | depth | file types | when a path exists on both sides with different contents |
|------|--------|-------|------------|------------------------------------------------------------|
| `video` (built in) | `<root>/<star>/<files>` | 1 | every file | the longer video wins (ffprobe), the loser goes to the quarantine folder; unclear cases are kept |
| `manga` (built in) | `<root>/<title>/<pages>` or `<root>/<set>/<title>/<pages>` | any | every file, so a title stays whole | keep both and list it in `skipped_files.csv` |

Identical contents (same size and SHA-256) always just remove the source copy.

### Setting up your own profile

A profile is one JSON file, `<name>.json`, in the module's profiles folder (`ps_mover/profiles/`):

| key | meaning |
|-----|---------|
| `about` | one line describing it |
| `depth` | folder levels searched below each top folder: 1 = files directly inside, 2 = one level deeper, 0 = no limit |
| `patterns` | `null` for every file, or a list of file-name globs such as `["*.cbz", "*.pdf"]` (case-insensitive) |
| `conflict` | what to do when the same path exists on both sides with different contents: `duration` (longer video wins, via ffprobe), `larger` (bigger file wins), `newer` (newer file wins), `keep` (keep both, list it in `skipped_files.csv`). With the first three the loser goes to the quarantine folder `<dest>_superseded`. |

Two ways to make one:

1. **By command:** `psmover kinds -a comics -D 0 -e cbz,cbr,pdf -c larger -m "comic archives"`. Options left out keep
   their current value, so `psmover kinds -a video -D 2` changes just the depth of the built-in `video` (as a profile
   file that replaces it). `psmover kinds -r comics` deletes the file (a replaced built-in comes back).
2. **By hand:** copy `ps_mover/profiles/_template.json` to `ps_mover/profiles/comics.json` and edit it. Files whose names
   start with `_` are ignored. Invalid files are skipped with a message.

Then use it: `psmover run -k comics -s D:\comics -d B:\comics`. `psmover kinds` lists every profile and whether it is
built in or yours. `-F DIR` (or `$PS_MOVER_PROFILES`) uses a different profiles folder.

Each kind has its own work folder, `~/.ps_mover/<kind>` (database, log, csv files); `-w DIR` overrides it.

## Workers

`-W N` runs N folders at once. `-A` (`--auto-workers`, `-M/--auto-max N`) tries worker counts and settles on the
fastest (about 4 minutes per count, measuring the whole job: the copy, both SHA-256 reads and the switch to the next file; re-tests every 45 minutes). While it runs, the panel shows an
"Auto tune" box: status, best count and speed so far, the count under test and its speed so far, and what comes next.
Keys `w`, `+`, `-` change the count by hand and turn auto-tuning off.

## Speed limits

`psmover run` accepts `-O`/`--write-limit` (destination write cap) and `-I`/`--read-limit` (disk read cap for copying
and SHA-256 verification), shared across all workers so neither drive stalls out. Accept bare MB/s numbers (e.g. `50`),
suffixed rates (`50M`, `50MB/s`, `500K`, `1.5G`), or `0` for unlimited. Hotkeys `[o]` (write cap) and `[i]` (read cap)
let you set or clear both limits live while running.

## Tests

`py -m pytest tests` (temp folders go to `.pytest_tmp_root/` inside this module).
