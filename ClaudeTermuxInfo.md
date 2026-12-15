# Termux closeout report (authoritative)

Status date: 2026-12-15. Device: physical ARM64 Termux phone, Python 3.14.10 (`sys.platform` "android", `platform.system()` "Android", `aarch64`, platform tag `android-24-arm64_v8a`).
This report contains no credentials, tokens or private configuration. Paths use `~` for the home directory.

## 1. Final state of `main` (all pushed; remote verified equal to local)

| Repo | `main` / `origin/main` (full SHA) | This session's commits on `main` |
|---|---|---|
| scripts | `d43b95fd3ea9768aca1daf4fb1b1744705d31732` | `d51070bdab137c2156cf8ea362992f10bd6729f8` (Termux bootstrap, 13 pyscripts, code_tools, diff_utils), `a864691fc0b88c8128f4d44e5cf550a9366f93a8` (platform skip, pip-check), `d43b95fd3ea9768aca1daf4fb1b1744705d31732` (closeout fixes) |
| shared-python-modules | `4db96795f7b74d8080e12955c5062d274b70a455` | `b1c7939350005acdd003221f96954be32d274a4c` (mxc-platform-utils 0.9.1), `e4165085d016f1fd91e08c23b10bec01786c3c3c` (mxc-script-logging 0.1.2), merge `fdc93f32d92a5e11c3da321d363f4073ef0af8bb`, `4db96795f7b74d8080e12955c5062d274b70a455` (Android storage regression tests) |
| llm-agent-toolkit | `bcaf77e6c5e2c5bf08c38e03b1b65358a90998ad` | `e7e99cd1027f608adeb2b4084e73876b13592312` (Termux environment support), `bcaf77e6c5e2c5bf08c38e03b1b65358a90998ad` (restrict dependency repair) |
| dotfiles | `02c6192395c437b520ad638779bd2cd8d0fde3a4` | `02c6192395c437b520ad638779bd2cd8d0fde3a4` (`$HOME` instead of hard-coded home paths) |

This report is added in the commit immediately after the scripts SHA above. Feature branches pushed: scripts `fix/termux-closeout-20261215`, `fix/skip-unsupported-platform-modules`; shared-python-modules `fix/android-storage-regression-test`; llm-agent-toolkit `fix/termux-hardening-20261215`. Other session branches (`fix/termux-py314-bootstrap`, the two shared fix branches, `fix/portable-home-paths`, `fix/termux-support`) exist locally only; their commits are all contained in `main`.
No submodule pointer in any consumer references these repos (scripts: `pscripts`; dotfiles: `nvchad`, `powerlevel10k`; toolkit: skills reference repos), so no submodule reconciliation was required.

## 2. Backup branch `termux-backup-20261215` (preserved, NOT merged)

- Tip `90b65851af985a11d87e2089eeb6c92c564d4c99` (2026-04-11). Local only; no remote copy. 596 commits not in `origin/main`, merge-base `d5087ae8` (2025-08-01); `main` has 2535 commits since then.
- 554 of the 596 are patch-equivalent to commits already in `main` (rebased/divergent history), 41 are merge commits, and exactly 1 is patch-unique: `90b65851` "Add sysmon module" (TUI with 0.25 s refresh, drive letters, overall-first view; also tracked vdedup run artifacts).
- `main` already contains a differently structured `modules/sysmon` (sampler.py, README, tests). Recommendation: compare features manually; do not merge the branch; do not import the vdedup artifacts. Keep the branch until that review is done.

## 3. What was fixed and why

| Area | Root cause | Fix (commit) |
|---|---|---|
| Conflict markers in `c2c`, `bootstrap.sh`, `gl` | working tree had unresolved merges | reset to `origin/main`; old state saved on the backup branch |
| Bootstrap on Termux | `uv` cannot download Python; `.python-version` pins an uncacheable interpreter; ensurepip has no wheel; PyPI sdists for psutil/numpy/cryptography do not build on Android | bootstrap pins the system Python and uses `uv venv --seed` on Termux only; enables system site-packages; repairs missing pure-Python dependencies of pkg-provided packages only (d51070bd, d43b95fd) |
| 13 pyscripts did not compile | `__version__` above `from __future__` | moved below, versions 0.1.1 (d51070bd) |
| code_tools / diff_utils unusable | entry points referenced unpackaged modules; `packages.find` mapped nothing | explicit packaging, 0.2.1 / 0.1.1 (d51070bd); `__version__` strings synced (d43b95fd) |
| `is_linux()` False on Android | CPython 3.13+ reports "Android" | normalised in `system_utils.py` and `storage.py`, mxc-platform-utils 0.9.1 (b1c7939) |
| Launcher left the venv | `find_venv_python` called `.resolve()` | returns `abspath`, mxc-script-logging 0.1.2 (e416508) |
| Toolkit could not build its venv on Termux | no ensurepip wheel; isolation check rejected system site-packages | `toolkit_cli/environment.py` Termux path (e7e99cd, bcaf77e6) |
| Bootstrap failed on modules that cannot exist on Android | no per-platform skip | `[tool.scripts-setup] unsupported-platforms` read by `modules/setup.py`; declared for vdedup 0.19.1 and web_docs_processor 0.4.1 (a864691f) |
| `pip check` exit 1 aborted bootstrap | the `reliq` Android wheel tag is "not supported on this platform" | tolerated only on Android, and only for distributions whose installed WHEEL carries only `android_*` tags; everything else still fails (d43b95fd) |

Closeout corrections (d43b95fd, bcaf77e6, 4db96795):
1. Interpreter selection restored off Termux: `bootstrap.sh` and `bootstrap_latest.sh` use plain `uv venv --seed` / `python3 -m venv` as before; only Termux pins the system Python.
2. `pip check` exception restricted (see above).
3. Failed environment recreation preserves the working environment: `bootstrap.sh` and root `setup.py` move the old `.venv` aside and restore it if creation fails; the toolkit already backs up and restores, and now has a Termux-path test.
4. Automatic dependency repair restricted to dependencies of psutil, numpy, pillow, lxml, cryptography and matplotlib (bootstrap and toolkit), instead of anything `pip check` reports.
5. Environment creation is shared between `bootstrap.sh` and `bootstrap_latest.sh` via `scripts_setup/venv_common.sh`; `bootstrap_latest.sh --dry-run` creates and modifies nothing (tested). Root `setup.py` keeps its own Python implementation (pre-existing `uv venv --python sys.executable`), now with the same safe recreation.
6. Android storage regression tests added in shared-python-modules; both fail when the Android mapping is removed.
7. Stale `__version__` strings introduced by my version bumps corrected.

Reconciliation platform check (`llm-agent-toolkit/toolkit_cli/reconcile.py`, `_extract_requirement_name`): NOT a confirmed defect. On Android `sys.platform` is "android", so skipping `sys_platform == "linux"` requirements matches PEP 508 and pip. No change made. Limitation (pre-existing, any platform): only `sys_platform` markers for win32/linux/darwin are evaluated; consider `packaging.markers` later.

## 4. Installed state on this device (not touched by closeout)

- scripts venv (`~/scripts/.venv`): `mxc-platform-utils` 0.9.1 and `mxc-script-logging` 0.1.2, installed by pip from the local source directories `file://~/shared-python-modules/packages/cross-platform` and `.../script-logging` (not from PyPI, not from the built wheel/sdist).
- toolkit venv (`~/llm-agent-toolkit/.venv`): `mxc-script-logging` 0.1.1 (PyPI), `mxc-resource-metrics` 0.3.0, `mxc-termdash` 0.10.0; `mxc-platform-utils` not installed. Its launchers run `.venv/bin/python -I -m toolkit_cli.dispatch` and do not use the script-logging launcher helper, so the 0.1.1 resolve bug does not affect them.
- Launcher interpreter (measured): with 0.1.2 the helper returns `~/scripts/.venv/bin/python` (stays in the venv); with 0.1.1 it returns `/usr/bin/python3.14` (escapes the venv). Wrappers call `ROOT/.venv/bin/python`, a symlink to the system `python3.14`.

### Temporary recovery command and the bootstrap limitation

A normal `./bootstrap.sh` (or `bootstrap_latest.sh`) REPLACES both packages with the PyPI 0.9.0 / 0.1.1, because `scripts_setup/shared_packages.py` treats any `file://` install whose path contains `shared-python-modules` or `llm-agent-toolkit` as a checkout install. After that, `is_linux()` is False on Android and the launcher leaves the venv (about 20 `bin/` commands fail: clipboard commands, `replacer`, `proc_stats`, `folder_stats`, `monitor-disks`, `check_pytests`, `run_with_history`, ...). Recovery:

`~/scripts/.venv/bin/python -m pip install --no-deps --force-reinstall ~/shared-python-modules/packages/cross-platform ~/shared-python-modules/packages/script-logging`

The closeout did not run bootstrap against the live install, to keep the corrected packages. The limitation ends only when corrected versions are published to PyPI (section 6) or an approved qualified wheelhouse is added (deferred).

## 5. Commands run, exit codes and test results

Live checks:
- `bootstrap.sh -v` (before the closeout edits): exit 0, no errors or warnings, vdedup and web_docs_processor skipped with reasons. It replaced the fixed packages (see above), then they were reinstalled by hand.
- dotfiles `setup/symlinks.sh`: exit 0 after adopting `codex.custom-skill.test-verify` via `local-agent setup plan/apply` (resource-scoped); toolkit status "IN SYNC". Receipt and backups are under `~/.local/share/local-agent/`.
- `bootstrap_latest.sh --dry-run` on the live install after the closeout edits: exit 0, "Dry run: no changes made", packages remained 0.9.1 / 0.1.2.
- Shared helpers on the device: scratch venv created with real `uv` via `_create_venv`, pip present, psutil importable after `_termux_enable_system_site_packages`; a forced creation failure restored the original venv and left no backup directory.
- Bounded smoke test (clean environment, `--help`, 20 s cap, with the corrected packages installed): 21 of 21 commands exit 0: c2c, replacer, proc_stats, copy_to_clipboard, clipboard_replace, folder_stats, monitor-disks, check_pytests, append_clipboard, print_clipboard, set_clipboard_text, space_converter, run_with_history, run_installers, convert_repo_to_pdf, convert_repo_to_pdf_v2, clipboard_diff, output_to_clipboard, replace_with_clipboard, copy_buffer_to_clipboard, copy_log_to_clipboard. `clipboard_replace` prints a Python 3.14 `SyntaxWarning` (`pyscripts/clipboard_replace.py:165`). An earlier full `bin/` sweep with the corrected packages gave 220 ok / 10 failing (stale entries and optional dependencies, listed in section 7).
- `pip check`: scripts venv exits 1 only for `reliq 0.0.48 is not supported on this platform` (tolerated by bootstrap); toolkit venv clean.

Targeted tests on the merged candidates (all passed; pipes did not record pytest exit codes, so "passed" means zero failures in the summary):
- scripts: `tests/shared_packages_pip_check_test.py`, `tests/bootstrap_termux_scope_test.py`, `tests/setup_recreate_venv_test.py`, `tests/setup_platform_skip_test.py`: 22 passed.
- shared-python-modules: `packages/cross-platform/tests/storage_test.py`: 9 passed; with the Android mapping removed 2 fail (regression proof).
- llm-agent-toolkit: `tests/test_toolkit_installation_and_launchers.py`: 33 passed, 1 failed (baseline), 1 skipped.

Full suites, candidate versus pre-session baseline, each run from a clean worktree with the scripts venv interpreter (pytest exit 1 in every repo because of baseline failures):

| Suite | Baseline | Candidate | New failures |
|---|---|---|---|
| scripts (`tests`, `scripts_setup/tests`, `modules/code_tools`, `modules/diff_utils`, `pyscripts/tests`) at `632eedb1` | 105 failed, 342 passed, 24 errors | 101 failed, 483 passed, 13 errors | 0 regressions; 5 tests in 3 files that could not be imported before now run and fail on stale or Windows-only assertions (`diff_utils test_cli`, `file_kit test_summarize_and_du`, 3 in `migrate_repo_paths_test.py`) |
| shared-python-modules (per package) at `9c44fba` | 4 failed | 4 failed, 3 more passed | 0 |
| llm-agent-toolkit (`tests`) at `ecc05bb` | 39 failed, 117 passed, 1 error | 37 failed, 124 passed, 1 error | 0; 2 fixed |

An in-place run inside `~/scripts` showed 4 extra failures that came from the live `.venv` (tests that require `sys.prefix` to differ from the repo venv, plus leftover local files); they vanish in a clean worktree and are not regressions.

## 6. Release candidates (NOT published; publication not authorized from Termux)

Public PyPI today: `mxc-platform-utils` 0.9.0 and `mxc-script-logging` 0.1.1 only.
Source: tags `mxc-platform-utils/v0.9.1` and `mxc-script-logging/v0.1.2`, both lightweight tags on `fdc93f32d92a5e11c3da321d363f4073ef0af8bb`, pushed to the remote and left untouched. `main` has one later test-only commit (`4db96795`); build from the tags, because an sdist built from `main` may differ.

Artifacts built on Termux from a clean tree at that commit (`shared-python-modules/dist/`, gitignored, so NOT in the repository):

| File | SHA-256 |
|---|---|
| `mxc_platform_utils-0.9.1-py3-none-any.whl` | `2ba73bd48c3723694f1365222ce52f911f87facf3d668030e66343df74256366` |
| `mxc_platform_utils-0.9.1.tar.gz` | `c2084ac72c78bb4eb5d8418895ec3ec552f92d9c1379c655e37ed0830f423ef9` |
| `mxc_script_logging-0.1.2-py3-none-any.whl` | `e186ac19157ac4a31d8213f9ab17ffa78fe6d60dd11b78d2a11e141a65aa382a` |
| `mxc_script_logging-0.1.2.tar.gz` | `6921757e9984e61fdef592dafb8eba0480eab5965918563f0284861882e8ef80` |

Metadata checked: names/versions correct; `Requires-Python` `>=3.9` (platform-utils) and `>=3.8` (script-logging). Digests matched `SHA256SUMS.txt`.
NOT done: `twine check` (twine's `nh3` dependency cannot load on Android), the installed-artifact qualification in `tools/validate_packages.py` (it runs twine first), a `pypi-manager prepare` release plan and its plan digest (pypi-manager is not installed here; no plan exists). Neither wheel nor sdist has been installed and validated in a clean environment. GitHub Actions cannot run for this account at present (jobs never start; reported by GitHub as an account-level restriction), and the owner does not use Actions for release.

### Instructions for the desktop release agent
1. Check out `shared-python-modules` at each tag; confirm the tag commit is on `main`.
2. `python -I -m pytest packages/<dir>/tests`; then `python -I tools/build_packages.py --clean --packages mxc-platform-utils mxc-script-logging`; `python -I tools/validate_packages.py --packages mxc-platform-utils mxc-script-logging`; `twine check dist/*`; compare SHA-256 values with the table above (a different digest is acceptable if metadata matches, but record both).
3. Prepare a release plan with `pypi-manager prepare` and have the owner approve its full digest. Publish with the owner's chosen route (local token via pypi-manager, or Trusted Publishing once Actions is available). Do not push the same release tag again for a token publish (the tags already exist), and do not rewrite them.
4. After publication: `pypi-manager verify`, then on the Termux phone run `./bootstrap.sh` and confirm `mxc-platform-utils` 0.9.1 and `mxc-script-logging` 0.1.2 remain, `is_linux()` is True, and the bin smoke test is clean.
5. Only after the versions are on PyPI, raise the lower bounds in `scripts/scripts_setup/shared_packages.py` (`mxc-platform-utils>=0.9.1,<0.10`, `mxc-script-logging>=0.1.2,<0.2`) and the toolkit pins (`modules/llm-interface`, `modules/agent_benchmark`) so resolution cannot select the old builds. Do not raise them before publication, or bootstrap will find no matching version.

### Instructions for the integration agents
- Pin submodules to the SHAs in section 1. The Android Termux lane should run native on the phone: `./bootstrap.sh`, `bootstrap_latest.sh --dry-run`, the smoke list in section 5, and the toolkit's `setup.py -p agents -x -M -P <system python>`.
- Until the PyPI release or an explicitly selected, qualified wheelhouse exists, qualification on Termux must either run the recovery command above after bootstrap or expect the old packages. A wheelhouse needs: explicit selection (flag or env, never implicit discovery of `~/shared-python-modules`), clean-environment qualification of wheel and sdist, recorded digests (a find-links install leaves no `direct_url.json`, so provenance would look like PyPI), and a bootstrap rule that does not misclassify wheelhouse paths as checkout installs. The toolkit `setup.py` already accepts `--find-links`; scripts bootstrap does not.
- Baseline failures above are environment-specific and must be tracked separately from regressions.

## 7. Remaining defects (deferred; none introduced this session unless noted)

| Item | Evidence / path | Suggested owner |
|---|---|---|
| `permissions_manager` imports missing `cross_platform.permissions_presets` (never in any commit) | `pyscripts/permissions_manager.py`; 9 errors in `pyscripts/tests/permissions_manager_test.py` | scripts + shared-python-modules (cross-platform) |
| `file_manager.py` corrupt f-string since the first commit; nothing imports it | `modules/file_utils/file_manager.py:73` | scripts |
| `gh_to_pdf` import error `markdown_it.extensions`; `download_dataset` needs `datasets` | `bin/gh_to_pdf`, `bin/download_dataset` | scripts |
| `SyntaxWarning` on Python 3.14 | `pyscripts/clipboard_replace.py:165` | scripts |
| Six stale untracked `bin/` entries | `copyScreencapToObsidian`, `get_file_type_from_releases2`, `output_to_clipboard.old`, `.old2`, `sysmonmy`, `video_dedupe` (plus `pytesseract` treats `--help` as a file) | scripts owner (user) |
| `bootstrap_latest.sh --dry-run` reports "Shared packages 5/5 verified" although a real run replaces checkout installs | observed once; `scripts_setup/shared_packages.py` dry-run path | scripts |
| Baseline test failures: scripts 101 failed + 13 errors (top files: `run_history_process_test.py` 18, `copy_to_clipboard_test.py` 17, `github_repos_info_test.py` 11, `permissions_manager_test.py` 9, `run_pattern_test.py` 6); toolkit 37 failed (`test_selective_validation.py` 20, `test_p3c_clipboard_consumers.py` 9, `test_process.py` 4, `test_posix_launcher_forwards_arguments_and_exit_code` 1, and others); shared 4 (2 lock tests, 1 Windows path test, 1 needing `pwsh`) | logs reproduce with the suite commands above | respective repo owners |
| `reconcile.py` marker heuristic evaluates only some `sys_platform` markers | `llm-agent-toolkit/toolkit_cli/reconcile.py:127-140` | llm-agent-toolkit |
| vdedup and web_docs_processor cannot install on Android (CUDA torch; `playwright==1.59.0`) | now skipped via `unsupported-platforms` | upstream dependency limits |

Deferred by instruction: wheelhouse infrastructure, PyPI publication and release management, generalized dependency resolution, repository-wide platform-detection refactoring, integration-lab changes, exhaustive test repair, repair of unrelated broken scripts.

## 8. Local, user-owned or untracked items left alone

- dotfiles: your uncommitted edits to `zsh_configs/aliases.zsh` and `symlinked/llms/claude/settings.json`, plus untracked `.claude/`, `node_modules/`, `package-lock.json`; the `nvchad` submodule marker.
- scripts: untracked `package-lock.json`.
- Local-only branches listed in section 1 and `termux-backup-20261215`.
