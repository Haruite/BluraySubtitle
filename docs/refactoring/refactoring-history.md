# Refactoring History

English | [简体中文](refactoring-history.zh-Hans.md)

## Purpose

This document is the durable record of the Python refactor. It records what each completed phase or workflow changed, which behavior changed, what was tested, and what was deliberately deferred.

The detailed Phase 1 analysis remains in [Phase 1 Refactoring Contract and Configuration Matrix](phase-1-contract-and-configuration-matrix.md). All future changes must also follow the mandatory [Code Modification Standards](../development/code-standards.md).

## Maintenance Rule

Every completed refactoring or major change must update this file and its Simplified Chinese counterpart in the same change. Ordinary changes do not require a history entry. Each entry must include:

- scope and commit;
- redundant or conflicting paths removed;
- business-logic changes, including old and new behavior;
- documentation and i18n changes;
- automated checks and remaining manual media checks;
- explicitly deferred work.

History entries must reflect the author's documented intent. Unresolved behavior must be recorded as unresolved rather than given an invented conclusion.

## Status

| Stage | Scope | Status | Commit |
| --- | --- | --- | --- |
| Phase 1 | Contract, configuration matrix, and safety baseline | Complete | `d0262d5` |
| Phase 2 | GUI-to-worker-to-service configuration ownership | Complete | `ceb2927` |
| Phase 3.1 | Merge Subtitles workflow | Complete | `7def4df` |
| Phase 3.2 | Add Chapters workflow | Complete | `107cea1` |
| Phase 3.3 | Blu-ray Remux workflow | Complete | `b89f995` |
| Phase 3.4 | Blu-ray Encode workflow | Complete | `d4adee2` |
| Phase 3.5 | SP, track alignment, and missing-track repair | Complete | `51fbbea` |
| Phase 3.6 | Audio conversion and Dolby Vision | Complete | `3f74ca0` |
| Phase 4 | Shared logic and execution boundaries | Complete | `c50f4e9` |
| Phase 5 | Base contracts, i18n, naming, and algorithm notes | Complete | `b26803b` |
| Phase 6 | Transport and subtitle parsers | Complete | `ef9ea71` |

## Phase 1 — Contract and Safety Baseline

Date: 2026-07-20 Commit: `d0262d5` (`chore: establish phase 1 refactoring baseline`)

### Scope

- Scanned the Python project and documented the existing GUI/configuration/service flow.
- Recorded confirmed product rules and unresolved ownership problems.
- Established regression and static-analysis infrastructure before changing workflows.

### Implementation

- Added the Phase 1 contract and configuration matrix.
- Synchronized the declarations in `gui_base.py` and `service_base.py` with their split mixins for IDE compatibility.
- Added the split-contract checker and the i18n debt ratchet.
- Added source-integrity, configuration-characterization, pure-helper, and static-quality tests.
- Added `run_tests.py` as the concentrated test entry point.
- Established CRLF for newly added non-shell files.

### Logic Changes

No intended product workflow behavior changed. This phase established the rules and characterization boundary needed to identify later behavior changes safely.

The confirmed contracts included:

- current GUI values are authoritative;
- an invalid explicit value must cause an error, not a fallback;
- deterministic output collisions are errors;
- Blu-ray DIY remains visible but incomplete;
- track-language edits must be applied, while generic video conversion is not part of Remux or Encode;
- public facade/API compatibility is not a refactoring requirement.

### Verification

- Python parsing and import smoke tests.
- Configuration and pure-helper characterization tests.
- i18n audit baseline.
- GUI/service split-contract audit.

### Deferred

No production workflow was rewritten. The configuration boundary and each workflow remained scheduled for later phases.

## Phase 2 — Explicit GUI and Runtime Configuration

Date: 2026-07-20 Commit: `ceb2927` (`refactor: unify GUI and runtime task configuration`)

### Scope

Established one explicit configuration path from the current GUI state through workers into Remux/Encode services.

### Redundant or Conflicting Paths Removed

- Removed the legacy global `CONFIGURATION` state and its imports.
- Removed fallback from a failed current GUI configuration to an older snapshot.
- Removed worker-side preassignment of `BluraySubtitle.configuration` when the same configuration was already passed to the service.
- Removed output-name and row-alignment fallbacks that could detach visible GUI rows from runtime values.

### Logic Changes

- The current series configuration is regenerated from current widgets at launch; movie configuration is refreshed before capture.
- Empty or invalid current configuration now stops the task instead of reusing stale state.
- Workers pass the exact configuration object to the service boundary.
- Episode service paths require explicit configuration and reject invalid chapter ranges before writing.
- Every selected main MPLS must correspond to exactly one non-empty Remux command. Missing or extra command lines are launch errors.
- Visible episode output names and row ordering remain aligned with the request.
- Deterministic missing sources and invalid selected rows are reported before execution when practical.

### Documentation and i18n

- Updated both README versions with the WYSIWYG and no-stale-fallback rules.
- Documented the one-main-MPLS-to-one-command rule.
- Added bilingual error messages for configuration and row validation.

### Verification

- Added GUI configuration, command-count, output-name, invalid-range, and service-boundary tests.
- Added explicit RemuxWorker and EncodeWorker configuration-transfer tests.
- Added a source-integrity test proving that legacy global `CONFIGURATION` no longer exists.
- Ran Python compilation/import, i18n, split-contract, and repository tests.

### Deferred

This phase unified ownership but did not yet rewrite the individual Remux, Encode, SP, audio, or Dolby Vision workflows.

## Phase 3.1 — Merge Subtitles Workflow

Date: 2026-07-20 Commit: `7def4df` (`refactor: unify subtitle merge workflow`)

### Scope

Rebuilt Merge Subtitles as an independent request/worker/service workflow for both series and movie mode.

### Redundant or Conflicting Paths Removed

- Removed separate series/movie execution branches that rebuilt overlapping state.
- Removed reuse of stale subtitle checkbox state; selected rows are read from the table at launch.
- Removed hidden configuration preassignment in the worker.
- Removed output writing that could partially proceed before every deterministic collision was known.

### Logic Changes

- One immutable merge request captures the Blu-ray path, selected subtitle files, selected main playlists, suffix, completion option, and movie mappings.
- Series and movie mode use the same service entry point.
- SRT, ASS, SSA, and SUP are supported. Formats cannot be mixed within one merged output.
- The suffix is applied exactly as displayed in the GUI.
- Every planned disc-level and playlist-level output is derived before writing; duplicates or existing files abort the task without overwrite.
- SUP subtitles can be appended and written through the same subtitle-domain interface.
- **Complete Blu-ray Folder** is applied consistently in series and movie mode.

### Documentation and i18n

- Updated both README versions with supported formats, suffix behavior, output locations, and collision behavior.
- Added bilingual validation and output messages.

### Verification

- Added deterministic merge tests for SRT/SUP output, series/movie request capture, mapping errors, mixed formats, suffixes, and existing-output safety.
- Added the merge worker boundary test.
- Ran Python compilation/import, i18n, split-contract, and repository tests.

### Deferred

Merge-only changes did not redesign Add Chapters, Remux, Encode, SP, audio conversion, or Dolby Vision.

## Phase 3.2 — Add Chapters Workflow

Date: 2026-07-20 Commit: `107cea1` (`refactor: unify add chapters workflow`)

### Scope

Rebuilt Add Chapters as an independent GUI request, background worker, and plain-data service path.

### Redundant or Conflicting Paths Removed

- Removed synchronous execution from the GUI thread.
- Removed swallowed GUI configuration errors and fallback to legacy table/configuration behavior.
- Removed Qt table objects from the service boundary.
- Removed dependence on the shared working-directory `chapter.txt`.
- Removed the call to `completion()` that could misinterpret **Edit Original File Directly** as permission to complete the Blu-ray folder.

### Logic Changes

- The request captures the current visible MKV order, selected main playlists, exact source/output pairs, and direct-edit mode once at launch.
- MKVs and selected playlists are matched sequentially by duration and playlist chapter marks. `BD_Vol_NNN` is not required.
- All chapter documents are planned before any MKV is changed. If selected playlists cannot cover every MKV, the task fails before writing.
- Main playlists, MKV inputs, required MKVToolNix executables, duplicate paths, and existing outputs are checked before the worker starts when deterministic.
- Existing outputs are explicit errors.
- Chapter files are per-task temporary files.
- `mkvmerge` and `mkvpropedit` run without shell command-string construction; failure return codes are reported. MKVToolNix return code 1 remains accepted as success with warnings.
- A trivial single zero-time chapter still leaves a direct-edit source unchanged. In new-output mode, an output MKV is still created without adding that trivial chapter.

### Documentation and i18n

- Updated both README versions with ordering, playlist matching, direct-edit/new-output behavior, preflight, and collision rules.
- Added bilingual workflow, tool, mapping, and command-failure messages.
- Synchronized worker exports and GUI/service IDE base contracts.

### Verification

- Added tests for immutable request capture, direct-edit mode, current table order, output collisions, sequential multi-playlist matching without filename markers, pre-write mapping failure, worker/service boundaries, and trivial-chapter output.
- The concentrated repository run completed 49 tests successfully.
- Python compilation, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.

### Manual Media Checks Still Required

- New-output mode with real MKVs and MKVToolNix.
- Direct-edit mode on disposable MKV copies.
- Existing-output launch failure.
- Visible table reordering.
- Optional multi-main-MPLS sequential matching.

### Deferred

The legacy chapter entry still used internally by Remux/Encode remains until those workflows are refactored. Their broader orchestration was not changed in this batch.

## Windows Environment Setup Script — Phases 1–5

Date: 2026-07-23

### Summary

- Phase 1 added the elevated, bilingual Windows 10/11 x64 bootstrap, fixed paths, system proxy support, temporary-directory cleanup, and resumable state.
- Phase 2 added the Python and native build toolchain, including conditional MSYS2 setup only when compiled outputs need work.
- Phase 3 added the media inspection, muxing, conversion, and disc utility executables used by the application.
- Phase 4 added x264, multi-bit-depth x265 and SVT-AV1, fdkaac, and libass preparation.
- Phase 5 added the portable VapourSynth Classic environment with embedded Python 3.13, NumPy, VSEdit, scripts, and the 15 baseline plugins.
- All phases detect existing installations, skip satisfied components, and repair or upgrade components when required.

### Verification

- The single Windows setup test module contains 49 passing tests.
- PowerShell parsing, file-format, and whitespace checks passed.
- A complete clean-machine installation remains a manual verification.

## Phase 3.3 — Blu-ray Remux Workflow

Date: 2026-07-22 Commit: `b89f995` (`refactor(remux): rebuild main playlist workflow`)

### Scope

Rebuilt the Remux GUI request, worker boundary, preflight plan, main-playlist execution, and final output mapping. The existing fallback algorithms remain available, but now execute within one deterministic job per selected main playlist.

### Redundant or Conflicting Paths Removed

- Removed the worker's long list of mirrored GUI arguments and repeated service configuration assignments.
- Removed per-disc grouping that could execute only the first main playlist when several selected main playlists belonged to the same disc.
- Removed early output-directory creation and later directory scanning used to rediscover task outputs.
- Removed automatic output-name character replacement, numeric collision suffixes, and fallback to unrelated raw output files.
- Removed the forced **Complete Blu-ray Folder** state.

### Logic Changes

- One owned Remux request captures the current GUI configuration, selected main playlists, visible output names and languages, SP rows, track settings, default audio codec, movie mode, trimming, Dolby Vision, and folder-completion option.
- Selected main playlists are planned in visible order. Each selected main playlist must produce exactly one non-empty command and one execution job, including multiple main playlists from the same disc.
- The GUI command preview consumes the same seven-value command result as execution. If command generation fails, the preview remains empty and is rejected during configuration capture instead of synthesizing an executable-looking command without the planned output path or track options.
- Every theoretical command output and final GUI output path is derived before the output directory is created. Configuration-row counts, chapter ranges, duplicate paths, and existing files are validated before writing.
- Final names are applied exactly as displayed. A missing `.mkv` extension is appended; invalid Windows file names are explicit errors.
- A main command or fallback must produce every planned output for its job. Missing outputs now fail the task instead of being silently skipped; task-created partial expected outputs are removed after failure.
- Finalization consumes the planned output list rather than scanning the destination directory, and uses a task-local temporary chapter file.
- Chapter metadata is edited in the newly generated task outputs regardless of the folder-completion checkbox; that checkbox controls only Blu-ray folder completion.
- Languages saved by **Edit Tracks** are captured per main-playlist job, and `mkvpropedit` availability is checked before output creation. After either the primary command or any fallback succeeds, only the configured languages for included tracks are applied; the output is identified again and verified. Mapping, command, or verification failure fails the job and removes its newly created main outputs.
- Episode output order remains aligned with configuration order for later subtitle, language, SP, audio, and Dolby Vision processing.
- **Complete Blu-ray Folder** now follows the captured checkbox value exactly.

### Documentation and i18n

- Updated both README versions with the one-main-playlist-to-one-job rule, pre-write output planning, exact naming, collision behavior, strict completion, checkbox ownership, and verified main-output language correction.
- Added bilingual validation, command-failure, missing-output, output-mapping, and language-correction messages.
- Updated the service IDE compatibility declarations and the repository batch-movie caller.

### Verification

- Added tests for GUI request capture, complete command preview, failed-preview rejection, same-disc multiple main playlists, one-command jobs, duplicate and existing outputs, invalid chapter ranges before directory creation, failed commands, exact final naming, temporary chapter cleanup, language capture, preflight tool availability, fallback language correction, and verified `mkvpropedit` arguments.
- Updated worker-boundary and configuration-characterization tests for the explicit request contract.
- The concentrated repository run completed 58 tests successfully.
- Python compilation, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.

### Manual Media Checks Still Required

- Series Remux from `E:\BDMV`, including visible episode names, chapter ranges, subtitle languages, and track settings. Change at least one selected audio or subtitle language in **Edit Tracks**, then inspect the final MKV metadata.
- Movie Remux of the available Avatar and both Zootopia discs, especially their remux-fallback paths.
- Existing-output collision without any new output, and optional same-disc multiple-main-playlist order.
- **Complete Blu-ray Folder** both disabled and enabled; enabled tests must use a disposable source copy because completion changes the Blu-ray folder.

### Deferred

SP, including its own output-language mapping, track alignment and missing-track repair, audio conversion, and Dolby Vision internals were not redesigned in this workflow. Encode only adopts the shared main-Remux planning boundary needed to keep that code path working; its broader orchestration remains for Phase 3.4.

## Phase 3.4 — Blu-ray Encode Main Workflow

Date: 2026-07-22 Commit: `d4adee2` (`refactor(encode): unify Blu-ray and Remux encode workflows`)

### Scope

Rebuilt the Encode launch, worker, Blu-ray staging, and shared row-execution path for both Blu-ray and Remux inputs. SP mux algorithms, track alignment, missing-track repair, audio conversion algorithms, and Dolby Vision algorithms remain in their later workflow phases.

### Redundant or Conflicting Paths Removed

- Removed the duplicated Blu-ray/Remux GUI launch branches and their duplicated thread cleanup and signal wiring.
- Removed the worker's long mirrored parameter list in favor of one immutable Encode request.
- Removed `EncodeMkvFolderWorker` and the nested synchronous Worker call inside the service. Execution failures now propagate to the one GUI Worker instead of being converted into an inner signal and then followed by a false outer success.
- Removed parallel arrays for subtitles, output names, languages, VPy paths, configurations, and SP entries. Each visible row now owns its related values and exact output path.
- Removed directory scanning used to rediscover staged main outputs after Remux.
- Removed Encode's hidden **Complete Blu-ray Folder** read, forced enabled state, and `completion()` call.
- Removed legacy silent existing-output skips, best-effort copy failures, and runtime regeneration of a missing explicit VPy file. Remux-source resume now follows one explicit documented rule instead.

### Logic Changes

- One request captures the input mode, ordered main/SP rows, exact outputs, subtitles and languages, VPy paths, all encoder controls, trimming and Dolby Vision controls, and track settings before the worker starts.
- Both input modes use one Worker and one shared row executor. Source-specific code now only decides whether source MKVs already exist or must first be Remuxed into staging.
- Deterministic preflight checks the source, selected main playlists, row/configuration counts, VPy files, required tools, output containment and names, duplicate paths, strict Blu-ray output collisions, and a non-empty staging directory before worker launch.
- Blu-ray input uses the exact Remux main-job planner and finalizer. Planned names, chapters, fallback behavior, selected tracks, and track-language corrections are retained in the staged sources before encoding.
- Encode never completes or mutates the selected Blu-ray source. It owns only its disc subfolder under `_encode_remux_stage`; cleanup does not remove a pre-existing staging parent.
- Remux input keeps non-MKV companion files at their relative paths. External subtitle filenames follow each visible main output basename in both input modes. Duplicate destinations within one request and copy failures are errors.
- Blu-ray input rejects existing planned outputs. Remux input treats existing planned main/SP outputs, external subtitles, and companion files as completed, reports each skip, and continues with the remaining rows without overwriting anything.
- Missing row outputs after `encode_task` are errors. A nonzero encoder pipeline, missing encoded elementary stream, failed VPy source update, failed Dolby Vision preparation/injection, or failed final `mkvmerge` now stops the task. Video encode failure cannot continue into audio processing and accidentally mux the original video.
- Episode-linked SP rows remain represented in the request but are not encoded twice after their staged effect has already been applied to the main source.

### Documentation and i18n

- Updated both README versions with the single-request contract, preflight, exact outputs, staging ownership, companion/external-subtitle behavior, and strict pipeline failure behavior.
- Added bilingual Encode preflight, progress, missing-output, tool, VPy, and pipeline-failure messages.
- Synchronized service IDE declarations and removed the obsolete worker exports.

### Verification

- Added focused tests for GUI request capture without the hidden checkbox, duplicate outputs, strict Blu-ray collisions, resumable Remux outputs and sidecars, output containment, missing VPy files, shared executor failure behavior, Blu-ray staging ownership, and encoder-failure propagation before audio/mux.
- Updated the worker boundary test for the immutable request.
- The concentrated repository run completed 114 tests successfully.
- Python compilation, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.

### Manual Media Checks Still Required

- Encode one short anime episode from `E:\BDMV` and verify the visible output name, chapters, selected tracks, edited track languages, chosen VPy, encoder, bit depth, parameters, subtitle mode, and lossless-audio choice.
- Encode a short test from a Remux folder and verify the same settings plus external-subtitle naming and relative companion-file copies.
- Confirm Blu-ray input rejects an existing main/SP output before writing any new final output.
- Start a Remux-source task with some existing main/SP/subtitle/companion outputs and some missing outputs; confirm existing files remain unchanged, each skip is reported, and the remaining outputs are produced.
- Force an encoder failure with a disposable short task and confirm that no final MKV is reported as successful.
- Exercise a Dolby Vision source with supported settings and an intentionally unsupported setting. Use disposable output/staging directories; the source Blu-ray directory should remain unchanged.

### Deferred

SP muxing and special-output algorithms, track alignment and missing-track repair, lossless-audio conversion internals, and Dolby Vision preparation/injection internals were not redesigned. This phase changes only their request/orchestration boundary and failure propagation where required to make the Encode main workflow truthful.

## Phase 3.5 — SP, Track Alignment, and Missing-Track Repair

Date: 2026-07-24 Commit: `51fbbea` (`refactor(sp): rebuild SP and track-alignment workflow`)

### Scope

Rebuilt SP request capture, preflight planning, mux/extract execution, episode-linked SP handling, track-aligned fallback, and missing-track repair. Remux and Blu-ray-source Encode now use the same SP planner and executor.

### Redundant or Conflicting Paths Removed

- Removed the legacy SP executor that rediscovered sources and outputs at runtime, swallowed command failures, and continued after selected rows failed.
- Removed the old directory-rescan SP branch and the separate single-clip and multi-clip aligned fallback implementations.
- Removed unused duplicate silence-patching and slot-planning helpers.
- Removed the track-editor side effect that copied an SP row's audio/subtitle selection into the main-playlist configuration.
- Replaced best-effort shell execution in the SP primary, raw extraction, image extraction, episode-linked mux, chapter restore, silence generation, and aligned concatenation paths with checked argument-list execution.

### Logic Changes

- Each visible SP row is captured as an immutable entry. Remux and Blu-ray-source Encode refuse to launch while the SP track scan is still running.
- All selected non-empty SP rows are planned before the task creates its first output directory. Planning resolves the exact source, exact visible output, selected tracks, edited languages, duplicate/existing outputs, and episode-output links.
- Unchecked rows and rows whose empty output name intentionally represents no selected track remain skipped. Any other selected SP failure now stops the task instead of being silently ignored.
- Container muxing explicitly disables unselected audio/subtitle tracks, and `.mka`/`.mks` outputs explicitly disable video. The exact GUI output name is used without runtime renaming or output rediscovery.
- SP track languages are applied and verified on standalone container outputs. Episode-linked SP languages are applied only to newly appended SP tracks; the original episode is atomically replaced only after mux, chapter restoration, and language verification succeed. Raw/image outputs reject language metadata before execution.
- One shared aligned fallback now handles both one-clip and multi-clip playlists. It maps each clip to the reference PID layout, requires tsMuxer to recover missing non-audio tracks, tries tsMuxer for missing audio, fills only the remaining audio gaps with format-matched silence, and verifies the final PID set before using the result.
- `mkvmerge` return code 1 is consistently accepted as success with warnings in the aligned fallback, while a missing planned output still fails the task.

### Documentation and i18n

- Updated both README versions with exact SP request behavior, failure handling, language support, unified alignment, and the tsMuxer-before-silence repair order.
- Added bilingual SP scan, preflight, execution, language, source, output, chapter, and fallback messages.
- Synchronized the service IDE compatibility declarations and updated the batch Remux caller for the typed SP contract.

### Verification

- Added focused tests for exact SP outputs/tracks/languages, missing captured configuration, existing outputs, episode links, explicit track disabling, selected-row failure, shared single-clip fallback, tsMuxer-unavailable audio silence, and unrecoverable non-audio tracks.
- The concentrated repository run completed 125 tests successfully.
- Python compilation/import, i18n audit, split-contract audit, and `git diff --check` passed before the final line-ending audit.

### Manual Media Checks Still Required

- Remux an anime disc from `E:\BDMV` with several selected and unselected SP rows; verify visible output names, raw/container/image types, chapters, track selection, and existing-output rejection.
- Edit one SP audio or subtitle language and verify the final `.mkv`, `.mka`, or `.mks` metadata. Also test an episode-linked SP row and confirm the episode chapters and original tracks remain intact.
- Exercise both a one-clip and a multi-clip track-aligned fallback. Confirm missing audio is recovered by tsMuxer when available and uses silence only when recovery is unavailable; an unrecoverable missing subtitle/video track must fail.
- Repeat the selected SP checks through Blu-ray-source Encode staging. The original Blu-ray directory must remain unchanged.

### Deferred

Audio-conversion algorithms and Dolby Vision preparation/injection remain Phase 3.6. This phase only preserves their existing integration points while refactoring SP and track alignment.

## Phase 3.6 — Audio Conversion and Dolby Vision

Date: 2026-07-24 Commit: `3f74ca0` (`refactor: simplify audio conversion and Dolby Vision handling`)

### Scope

Rebuilt the Encode audio-conversion and Dolby Vision paths around the immutable per-row request. Removed hidden Remux audio conversion, unified Dolby Vision command execution, and made non-fallback conversion or Dolby Vision preservation failures stop the task.

### Redundant or Conflicting Paths Removed

- Removed post-Remux audio conversion and the hidden dependency on Encode's default/per-track audio settings. Remux now preserves the selected source audio exactly.
- Removed the legacy audio path that rescanned output folders, used fuzzy global track maps, extracted container tracks into guessed elementary-stream names, and silently removed or substituted tracks after conversion failures.
- Removed duplicate FLAC/extraction/conversion entry points, temporary `info.json` state, output-size fallback decisions, and silent/duplicate-audio cleanup heuristics.
- Removed the duplicated Encode Dolby Vision helpers, shared work folder, shell command construction, and separate BL/EL mux implementation. Encode injection and Remux BL/EL mux now use one checked module.

### Logic Changes

- Each visible Encode row captures its selected audio/subtitle track IDs, effective FLAC/AAC/Opus choice for every selected audio track, and edited track languages before the Worker starts.
- Only PCM, TrueHD/MLP, DTS-family, and FLAC tracks are conversion candidates. Lossy audio remains unchanged, and FLAC selected as FLAC is not recompressed.
- Remux-source preflight identifies the selected audio before launch and checks only tools required by actual conversions. Existing checkpoint outputs, lossy audio, and FLAC-to-FLAC selections do not add unnecessary tool requirements.
- Selected audio tracks retain their source order and their language, name, default/forced flags, and delay metadata. Except for the documented TrueHD Atmos preservation fallback, a selected conversion, extraction, final mux, or verification failure stops the row; the final output is replaced atomically only after verification succeeds.
- TrueHD Atmos is converted only after `truehdd` successfully decodes presentation 2. If `truehdd` is unavailable or its decode fails, that track skips conversion and the original TrueHD stream is retained. Standalone `.mka` SP outputs stay as `.mka` containers.
- Blu-ray-source Encode applies languages during its owned staging Remux and does not reinterpret the original Blu-ray track IDs during the final mux. Episode-linked SP audio choices follow the appended staged-track order.
- Remux's **Mux Dolby Vision** option continues to control whether compatible base and enhancement layers are combined as profile 8.1. Disabled means the enhancement layer is excluded.
- Encode Dolby Vision preservation uses mode 2 RPU conversion in a unique task-owned work folder and injects only into an x265 10-bit or 12-bit HEVC stream. SVT-AV1 accepts Dolby Vision sources but emits an explicit task message and omits Dolby Vision metadata because the current toolchain cannot author AV1 Dolby Vision profile 10. x264 and x265 8-bit preservation requests are rejected. Output replacement and cleanup are task-scoped.

### Documentation and i18n

- Updated both README versions with the Remux/Encode audio boundary, the TrueHD Atmos preservation fallback, explicit failures, and the current x265/SVT-AV1 Dolby Vision behavior.
- Added bilingual audio extraction, conversion, TrueHD Atmos preservation, mux verification, Dolby Vision preparation/injection, SVT-AV1 metadata-omission, cleanup, and unsupported-setting messages.
- Synchronized the service IDE compatibility declarations with the reduced implementation surface.

### Verification

- Added focused tests for preserving lossy audio, successful lossless replacement with metadata, TrueHD Atmos preservation when `truehdd` is unavailable or fails, exact track/language muxing, explicit conversion failure and cleanup, x265 Dolby Vision preservation restrictions, SVT-AV1 processing without Dolby Vision injection, mode 2 RPU preparation, atomic BL/EL replacement, and unique task work folders.
- Updated Encode/Remux request-capture and helper characterization tests for the new per-row contract and removed hidden Remux audio settings.
- The concentrated repository run completed 139 tests successfully.
- Python compilation, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.

### Manual Media Checks Still Required

- Encode a short anime title from `E:\BDMV` with multiple selected audio tracks and choose different FLAC/AAC/Opus targets. Verify audio order, codecs, languages, names, default/forced flags, delays, and that an existing lossy track remains unchanged.
- Repeat with a standalone `.mka` SP and an episode-linked SP; verify the output remains a valid container and appended-track choices match the GUI order.
- Change Encode audio choices, then run Blu-ray Remux for the same selection and confirm Remux audio is unchanged.
- Test Dolby Vision Remux with **Mux Dolby Vision** enabled and disabled, then Encode the Dolby Vision title with x265 10/12 bit and SVT-AV1. Confirm x265 retains profile 8.1, SVT-AV1 explicitly reports that Dolby Vision metadata is omitted, and x264/x265 8-bit preservation requests are rejected. Inspect every result with MediaInfo.
- Repeat the relevant checks on a disc that enters `remux-fallback`, including `E:\Movies\疯狂动物城2.Zootopia 2 2025 2160p UHD Blu-ray DoVi HDR10 HEVC TrueHD 7.1-x-man@HDSky`.

### Deferred

AV1 Dolby Vision profile 10 authoring remains deferred until the project has a verified compatible encoder and packaging path. Video transcoding from **Edit Tracks** and the unfinished Blu-ray DIY encode path also remain outside this phase.
## Phase 4 — Shared Logic and Execution Boundaries

Date: 2026-07-24 to 2026-07-25 Commit: `c50f4e9` (`refactor: consolidate shared logic and execution boundaries`)

### Scope

Simplified cross-workflow Python infrastructure after the workflow refactors. This phase consolidated configuration generation, displayed-time and M2TS-detail parsing, output-title resolution, track keys, binary integer reads, and external process execution without introducing a new product workflow.

### Redundant or Conflicting Paths Removed

- Removed the legacy table-based episode-configuration algorithm. GUI callers now adapt current selections to the single selected-MPLS generator instead of maintaining a second algorithm.
- Moved displayed-time parsing and SP M2TS-detail parsing, containment, and filtering to shared helpers; removed the duplicate GUI and service copies.
- Replaced repeated `main::`, `mkv::`, `mkvsp::`, and SP track-key construction with the shared track contracts.
- Consolidated the three duplicated subtitle-change configuration refresh blocks into one GUI operation and simplified the GUI output-title adapter to the existing service owner.
- Removed silent fallback from current GUI configuration generation to a separately regenerated default configuration.
- Removed disabled UI-performance, SP-diagnostic, and chapter-trace facades and their diagnostic-only variables.
- Removed duplicate Encode logging and shell-command wrappers, obsolete split-base declarations, unused imports, and assignments overwritten before their first use.
- Routed all subprocess-based external-tool launches through `run_command`; command lists run without a shell and command strings use the shell at this single boundary. VSEdit remains a Qt-owned `QProcess` because its completion signals synchronize temporary scripts, while OS file-association opens are not tool commands.
- Inlined one-use expression wrappers for playlist loop keys/durations, process flags, chapter timecodes, cache keys, output sanitizing, M2TS cache signatures, encoder arguments, and Remux-fallback PID/FPS/file-type/channel decisions; removed their matching split-base declarations.
- Replaced the branch-heavy Matroska codec-name and extraction-extension selectors with one `_MKV_CODEC_INFO` lookup table.
- Removed the unused `src/domain/subtitle.py` and `src/exports/subtitle_models.py` compatibility facades and the singular `M2TS.get_track_info()` compatibility wrapper.
- Removed a redundant relative seek in MKV duration parsing and file-size arithmetic whose result was always the same 512-KiB M2TS probe window.
- Removed the private `Chapter._unpack_byte()` and `M2TS.unpack_bytes()` implementations. Chapter/MPLS/CLPI integer decoding now uses `bdmv.core.unpack_bytes`, while M2TS reads each PCR header block once and sends its multi-byte value through the same decoder.

### Logic Changes

- The conflicting episode-tail tolerance is now consistently 300 seconds. The removed table algorithm already used 300 seconds, the selected-MPLS algorithm used 180 seconds, and both README versions document 300 seconds.
- A failure while rebuilding configuration from current GUI controls is no longer replaced by a newly generated default configuration. The original error reaches the existing GUI error boundary or task preflight.
- External process start and execution failures now follow the caller's existing checked return-code or exception path instead of the removed best-effort shell wrapper returning a synthetic `-1`.
- The incomplete GUI-local ffprobe wrapper started the tool but returned no stream list. Non-M2TS SP output-extension detection now reuses the complete service media probe instead of receiving `None`.
- Encode services now consume the canonical encoder and bit-depth values accepted by `validate_encode_request`. Unknown encoder labels are no longer converted to x265 and invalid bit depths are no longer converted to 10-bit after preflight; invalid configuration fails at the request boundary.
- Binary parser results, output-title rules, valid track selections, valid Remux/Encode/SP behavior, audio conversion, and Dolby Vision product behavior are otherwise unchanged.

### Documentation and i18n

- No README product change was required because the retained 300-second rule already matches both README versions.
- No new user-visible string was introduced; the i18n debt ratchet remains unchanged.
- Synchronized this history entry in English and Simplified Chinese.

### Verification

- Source Python lines decreased from 35,671 to 34,420; function definitions decreased from 1,419 to 1,308.
- Non-stub functions of six lines or fewer decreased from 213 to 177. A repository-wide one-use helper audit retained short functions only when they are callbacks, serialization/process-pool entry points, data-model methods, or independently meaningful parser/domain operations.
- A repository-wide AST audit found no duplicate function definitions in modified modules; the remaining short-function list was reviewed by role instead of line count alone.
- Before and after the binary-reader consolidation, structured snapshots from `00000.m2ts`, `00003.mpls`, and `00003.clpi` on the specified Cyberpunk: Edgerunners disc were identical in every field. The comparison covered PCR/PTS values, durations, frame rate, total frames, tracks, content type, complete MPLS/CLPI parse trees, chapters, PID languages, and byte-identical MPLS serialization.
- The concentrated repository run completed 138 tests successfully; the test for a deleted argument-splitting helper was replaced by an Encode workflow assertion on the resulting encoder command.
- Python compilation/import, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.

### Manual Media Checks Still Required

- Change subtitle selection/order and chapter bounds in the GUI, then verify the visible Remux/Encode rows remain the configuration used at launch and that an invalid current value reports an error without a default fallback.
- Run one short Remux and one short Encode task to cover the unified Windows command boundary, then inspect final names, tracks, languages, and chapters.
- Use an SP-bearing disc to verify the shared M2TS-detail containment/filtering keeps the existing selected/unselected behavior and output names.

### Deferred

The remaining very long functions represent existing independent GUI construction or workflow stages and were not split merely to reduce their measured length. Blu-ray DIY encoding and generic video conversion in Edit Tracks remain outside this phase.

## Phase 5 — Base Contracts, i18n, Naming, and Algorithm Notes

Date: 2026-07-25 Commit: `b26803b` (`refactor: complete phase 5 contracts and workflow cleanup`)

### Scope

Made the GUI/service split contracts reproducible, completed the remaining source-language cleanup, replaced unclear fallback and timeline names, documented the algorithms most likely to need future maintenance, and removed a file that existed only to hold an empty cancellation sentinel.

### Structural Changes

- `tools/check_split_contracts.py` now generates and verifies the marked method-declaration sections in both `gui_base.py` and `service_base.py`. `--write` updates both bases from their mixins; the normal check fails when either generated section is stale, and repeated generation is byte-stable.
- Replaced the private `_Cancelled` class and its dedicated `services/cancelled.py` module with the shared `runtime.TaskCancelled` exception. GUI workers and service mixins now use the same cancellation type.
- Removed hard-coded Simplified Chinese from source modules. GUI headers, language names, task labels, hints, and other translated strings now start from English source text and resolve through `I18N_ZH_TO_EN`.
- Replaced abbreviated fallback, chapter-window, track-map, input-path, and Dolby Vision variables with names that describe their role. Removed unused values and one-use formatting/parsing wrappers encountered during the same edits.
- Added English comments for chapter half-open ranges, split-timeline projection, first-play-item PID slots, Matroska input-local TIDs, episode-linked SP mapping, missing-track repair, PCM silence generation, and Dolby Vision profile conversion.

### Logic Changes

- Track-aligned Remux fallback now uses only tracks visible and selected in Edit Tracks. First-M2TS streams hidden by the MPLS are excluded, selected video indexes are mapped to each later clip, and recovered tracks or silence keep the GUI selection order instead of numeric PID order.
- A video-only dual-layer Dolby Vision SP retains the base-layer PID as one logical output slot when **Mux Dolby Vision** is enabled. The raw BL/EL tracks remain excluded from the direct Matroska input, and the combined video can be muxed without an audio/subtitle base MKV.
- Each multi-clip fallback part removes its own `*_tsmux_out` and `*_audrec_tsmux_out` directory immediately after that part succeeds or fails; final part MKVs remain available for concatenation.
- Every repair merge rebuilds the current PID-to-Matroska-TID map before a later repair stage. This prevents a track reorder caused by one merge from leaving stale TIDs for the next merge.
- Missing non-audio tracks remain an all-or-nothing tsMuxer repair. Missing audio first uses tsMuxer and falls back to PCM silence only when demux is unavailable; the silence inherits sample rate, channel count, and bit depth from the reference slot. The obsolete source-codec whitelist was removed because the generated replacement is PCM regardless of the missing codec name.
- Fallback now accepts only the exact planned part output. It no longer searches for an arbitrary same-prefix intermediate MKV and promotes that file as a successful result.
- Chapter-bound lookup now uses `bisect_left` for the existing monotonic one-millisecond-tolerant boundary rule. The resulting half-open chapter ranges and rebased timestamps are unchanged.
- Episode-linked SP accepts only a valid `stream_id` or `original_transport_stream_id` as the transport PID. A selected SP track without either value fails explicitly; `properties.number` is no longer interpreted as a PID.
- Blu-ray Remux now captures a default-enabled **Convert lossless audio to FLAC** option. After main chapters and all SP muxing are complete, every final Matroska output converts selected lossless audio to FLAC in place through the shared verified audio pipeline; lossy audio and existing FLAC remain unchanged, and disabling the option preserves source audio. AAC and Opus remain Encode-only choices.
- Blu-ray Encode explicitly disables Remux FLAC conversion in its staging request. Its staged source audio remains untouched until video encoding succeeds and the Encode final mux performs the configured per-track audio conversion.
- The shared FLAC target now uses the configured standalone `flac` encoder at compression level 8 with an explicit thread count. TrueHD/DTS-family inputs are decoded to PCM first when necessary; an unavailable or failed standalone encode falls back to `ffmpeg` at compression level 8, and partial FLAC output is removed before fallback. FFmpeg output for actual audio decoding and encoding remains visible.

### Documentation and i18n

- Updated both README versions to state precisely that fallback follows GUI-visible selected track order, excludes MPLS-hidden tracks, gives missing-audio PCM silence the reference sample rate, channel count, and bit depth, and requires real identify PID fields for episode-linked SP.
- Added the remaining GUI table headers and language label to `I18N_ZH_TO_EN`, corrected reversed source/translation entries, and regenerated the i18n debt baseline.
- Added bilingual Remux FLAC option, unavailable-state, and progress text; synchronized the current Remux/Encode audio boundary, compression level, visible FFmpeg output, and standalone FLAC priority/fallback rule in both README and code-standard versions.
- Synchronized this Phase 5 entry in English and Simplified Chinese.

### Verification

- The complete repository run passed all 155 tests, including regression coverage for GUI-visible selected PID order, MPLS-hidden track exclusion, per-clip selected-video mapping, video-only Dolby Vision SP fallback, per-part tsMuxer cleanup, default/disabled Remux FLAC conversion, standalone FLAC priority, level-8 visible ffmpeg fallback in both shared and SP paths, Encode staging audio preservation, explicit SP PID failure, and rejection of same-prefix fallback intermediates.
- Python compilation and source-import checks passed.
- A read-only check of `01478.mpls` / `00304.m2ts` on the Zootopia 2 disc identified only HEVC PIDs `0x1011` and `0x1015`; the corrected plan retained `0x1011` as video index `0` for the combined output.
- Real-tool one-second Matroska checks invoked `flac -8 -j 20` on the preferred path, then forced standalone failure and verified the fallback command used visible FFmpeg output with `-compression_level 8`. PCM converted to FLAC, AC-3 remained unchanged in the preferred-path check, order/language and final codec IDs were verified, and task-owned temporary files were removed.
- The i18n audit reports zero Chinese source comments, zero Chinese source strings outside `core/i18n.py`, and zero unmapped translation calls.
- Split-contract verification passes, and two consecutive `--write` runs produce identical base files.
- `git diff --check`, duplicate-definition/short-file review, and CRLF checks passed.

### Manual Media Checks Still Required

- Run track-aligned fallback on the known meat-paste/remux-fallback discs. Inspect track order, languages, missing-track recovery, chapters, and final duration with MediaInfo and mkvmerge identification.
- Use a case with an audio PID absent from the direct Matroska read. Confirm tsMuxer recovery is preferred and PCM silence is produced only when recovery fails.
- Test a multi-clip title whose fallback needs more than one repair stage, especially one whose first M2TS contains tracks hidden by the MPLS; ensure video, audio, and subtitle selections still match the GUI after each merge.
- Test episode-linked SP on a title whose mkvmerge identify data omits both accepted PID fields; verify the selected row fails with the affected track and source path instead of using `properties.number`.
- Review Simplified Chinese and English GUI table headers, language labels, task hints, and cancellation behavior.
- Exercise Remux and Encode Dolby Vision paths and inspect the resulting profile and track set.
- Run Blu-ray Remux with the FLAC option enabled and disabled on PCM, DTS-HD, TrueHD Atmos, existing FLAC, and lossy audio. Inspect codecs, track order, language/flags, chapters, attachments, and the `truehdd` preservation fallback.
- Run a short Blu-ray Encode and confirm its staging MKV retains source audio while the final output applies the per-track Encode choice only after video succeeds.

### Deferred

Blu-ray DIY encoding and generic video conversion in Edit Tracks remain outside this phase.

## Phase 6 — Transport and Subtitle Parsers

Date: 2026-07-25 Commit: `ef9ea71` (`refactor: complete phase 6 transport and subtitle parsers`)

### Scope

Refactored the M2TS transport parser, the shared media-information bridge, and the ASS-to-PGS converter. The work keeps parser behavior at explicit format boundaries, follows tsMuxer for permissive Blu-ray transport interpretation, and completes the Spp2Pgs-derived PGS timing and buffer rules used by this project.

### M2TS and Media Mapping

- Replaced per-packet file reads with one aligned transport-packet iterator that scans 4 MiB blocks and supports 192-byte M2TS and 188-byte MPEG-TS input. PTS scans, PAT/PMT assembly, frame-rate discovery, PCR duration, and IGS extraction now share this iterator.
- Kept PAT/PMT parsing permissive like tsMuxer: sections are assembled without requiring a valid CRC, multi-packet PMTs remain supported, and the first complete program map ends the normal track probe.
- Removed the PES-PTS frame-rate estimator. A HEVC VPS or AVC SPS now supplies the native timing fields using the same bit order and AVC/HEVC clock distinction as tsMuxer; unsupported native video codecs use the existing explicit ffprobe fallback only when a frame count is requested.
- Replaced the stateful PCR seek/read helpers with direct adaptation-field parsing. Clip duration uses the PCR clock used by tsMuxer and falls back to PTS only when PCR is unavailable; total frames use that duration and the unrounded native rate.
- Removed duplicate IGS PID discovery and reused the normal track parser. A caller-provided skipped-PID set is no longer mutated.
- Replaced three service-level result caches plus the PTS cache with one unchanged-file parser cache. Track, duration, frame-count, and PTS callers now share the same `M2TS` instance and its internal values; the file-size/mtime signature replaces it when the source changes.

### ASS to PGS

- The converter now uses the configured shared `LIBASS_PATH`; direct script execution exposes the repository root before loading the same setting. The selected job count applies to both rendering and PGS payload preparation.
- Corrected libass change handling so every unchanged frame extends the active subtitle segment. Segment ends are consistently exclusive, and identical pixels at different crop coordinates are no longer merged as one stationary subtitle.
- Added rational BDN frame-rate parsing and all eight Blu-ray frame-rate identifiers, including distinct 30 and 60 fps values. Unsupported rates fail instead of being silently mapped to the nearest identifier.
- Ported the Spp2Pgs integer BT.601/BT.709/BT.2020 color matrices, decode-duration formulas, minimum PTS intervals, initial transparent anchor, epoch-gap calculation, and ODS fragmentation sizes.
- Every ODS fragment now receives the selected object version. Because libass has already flattened simultaneous layers into one non-overlapping bitmap event, each clear composition releases the single palette/object slot; the next event redefines slot zero with an incremented palette and object version instead of imposing artificial 8-palette/64-object epoch limits.
- Invalid, overlapping, or decode-incompatible event timing now fails explicitly. The old compatibility path no longer shifts events or drops them silently.
- Removed duplicate packet builders, timecode converters, palette paths, one-use wrappers, redundant image dimensions, and the filename-based compatibility entry point. User-visible command-line text is English in source and has Simplified Chinese entries in `I18N_ZH_TO_EN`.

### Logic Changes

- HEVC and AVC frame counts are now derived from stream timing and tsMuxer-compatible PCR duration. This corrects the previous result that treated multi-access-unit HEVC PES timestamps as frame intervals and could report 6.85 or 11.987 fps with substantially too few frames.
- ASS animation and movement now retain their full unchanged duration and screen position. PGS output uses exact 30/60 fps identifiers, consistent fragment versions, and explicit timing errors rather than modified subtitle timing.
- Valid PAT/PMT track results, M2TS type classification, IGS extraction intent, ASS styling, output resolution, and public Remux/Encode/SP behavior are otherwise unchanged.

### Documentation and i18n

- No README change was required because this phase changes parser correctness and performance rather than a user workflow or option.
- Added bilingual ASS/BDN/PGS command-line descriptions, status messages, and parser errors to `I18N_ZH_TO_EN`.
- Synchronized this Phase 6 entry in English and Simplified Chinese.

### Verification

- Added focused synthetic M2TS/MPEG-TS tests for PAT/PMT tracks, PTS/PCR duration, HEVC VPS timing, total frames, packet-layout detection, and caller-owned PID-set preservation.
- Added ASS-to-PGS tests for all Blu-ray frame-rate identifiers, rational BDN rates, position-sensitive segment merging, full ODS fragment versioning, palette versioning, packet boundaries, and 30 fps PCS output.
- On the largest clips from the three specified movie discs, parsed PID/codec order and 23.976 timing matched tsMuxer. PCR durations matched tsMuxer at 1,888.704, 911.223, and 768.824 seconds; resulting frame counts are 45,284, 21,848, and 18,433. Track scans complete in about 0.003–0.006 seconds and native HEVC timing in about 0.014–0.029 seconds, compared with about 0.13 and 3.1 seconds respectively before this phase.
- The Cyberpunk: Edgerunners `00000.m2ts` AVC check matched tsMuxer for all nine tracks, 23.976 timing, and 1,440.720-second duration; the combined parser query completed in about 0.083 seconds.
- Converted the specified SPY×FAMILY episode 1 ASS into 522 PGS events. ffprobe identified a 1920×1080 `hdmv_pgs_subtitle` stream, and mkvmerge accepted and muxed the 19,956,542-byte SUP without warnings.
- The complete repository run passed all 163 tests. Python compilation, i18n audit, split-contract audit, `git diff --check`, and CRLF checks passed.
- Modified source files decreased by 826 net lines before adding focused tests and this history entry.

### Manual Media Checks Still Required

- Open the generated SPY×FAMILY SUP over the source video and inspect moving signs, fades, karaoke, boundaries between adjacent events, colors, and forced flags. A hardware-player or authored-disc check is still valuable for the compatibility path.
- Refresh an SP table containing single-frame menu clips and an IGS menu source; verify automatic selection and extracted menu images in the GUI.
- Exercise a VC-1 or MPEG-2 Blu-ray clip so the explicit ffprobe frame-rate fallback is covered with real media.

## Post-Phase 6 — Stabilization and Structural Cleanup

Date: 2026-07-25 Commit: Included in this change

### Scope

Corrected failures found while validating the completed refactor, made SP scan readiness an explicit launch boundary, and removed migration-era entry points and an obsolete Qt-dependent chapter path. The current request-based Remux, Encode, and Add Chapters workflows remain the only execution paths.

### SP Scan and Task Launch

- The visible Remux/Encode tables can finish loading before the background SP worker has scanned every row. Before Phase 6, native timing could take about 3.1 seconds per M2TS; a table with hundreds of SP rows could therefore remain active for minutes even though the main interface looked complete.
- The old `_sp_scan_in_progress` flag represented thread cleanup rather than result readiness. Earlier launch code could consequently report `SP track scan is still running` after the visible load completed; removing that check entirely allowed the opposite race, where a task could capture partially scanned SP rows.
- Task snapshot creation also rebuilt the SP table and started a second scan after the Execute-button readiness check, then immediately captured the request. This caused the first launch to report a missing track selection while the second scan was still filling rows. Launch snapshots no longer refresh GUI tables; the Execute boundary waits for an active scan and reports the exact row if a completed table still lacks captured track configuration instead of silently starting another full scan.
- Scan result readiness, worker identity, thread cleanup, pending launch, and scan failure are now separate states. The worker's already calculated track selection is applied directly without probing the same MPLS again on the GUI thread. A Remux or Blu-ray Encode click during the current scan is queued, and result completion is applied before the scan thread may stop. A successful scan and output-name recomputation resumes that exact function once; failure or cancellation does not start it.
- Results and completion/failure signals from a replaced worker are ignored. A failed scan remains invalid after its thread exits, so clicking Remux again cannot bypass the failure; refreshing the source starts a new scan and clears the failure only when that scan is valid.

### Other Corrections

- Shared SP FLAC conversion now accepts output only when decoding and encoding return success and create a non-empty file. A partial standalone-FLAC output is removed before the visible level-8 FFmpeg fallback, and a failed fallback cannot leave a false checkpoint.
- Remux-input Encode resume now treats only non-empty main/SP files, or the expected directory output for a directory source, as completed checkpoints. Empty files and wrong path types fail before encoding instead of being skipped. External subtitles and companion files still follow their documented file-exists resume rule.
- Manual chapter, attachment, and track extraction now report missing tools and failed commands, use the shared argument-list command entry, validate both exit status and created output, and remove failed temporary output.

### Structural Cleanup

- Removed unused `src.gui`, `runtime.gui_runtime`, and `exports.bdmv_parser` migration facades. No repository entry point, test, build script, or documentation imported them.
- Removed the unused Qt table-to-service chapter API and its filename-based `BD_Vol_NNN` grouping path. That path contradicted the established Add Chapters behavior, where externally supplied MKV files are matched to selected MPLS rows in current sorted order.
- Removed duplicate worker/service copies of track-selection and track-language request state; current jobs continue to receive both configurations explicitly from the immutable request.
- Regenerated both IDE base contracts after removing the obsolete methods and adding the SP lifecycle state.

### Documentation and i18n

- Recorded the actual Phase 6 commit as `ef9ea71` in both status tables and Phase 6 entries.
- Clarified in both README versions that Remux-input Encode resumes from non-empty main/SP checkpoints and rejects empty or type-mismatched paths.
- Added Simplified Chinese mappings for the SP wait/failure states and MKV extraction errors; source strings and comments remain English.

### Verification

- The complete repository run passed all 178 tests, including snapshot-without-refresh, queued SP launch, one-time resume, worker track-result reuse, missing-selection reporting, Remux-source Encode isolation, failed-scan blocking, stale-worker rejection, FLAC partial-output cleanup, invalid Encode checkpoints, and MKV extraction failures.
- Python compilation, source-import checks, i18n audit, split-contract verification, `git diff --check`, and CRLF checks passed.
- Two consecutive split-contract generation runs produce identical base files.

### Manual Media Checks Still Required

- Drag a large multi-disc source into Remux, click Execute while the SP scan is active, and confirm the task starts exactly once after the scan finishes. Then refresh or switch sources during a scan and confirm the replaced worker cannot alter the new table.
- Exercise an actual SP scan failure and confirm Remux remains blocked until the source is refreshed successfully.
- Resume a Remux-input Encode with valid completed outputs, an empty main/SP output, and a wrong-type path; verify only valid checkpoints are skipped.
- Run real standalone-FLAC success/failure fallback and manual MKV chapter/attachment/track extraction checks with the configured tools.

## Post-Phase 6 — Deterministic Audio Cleanup Restoration

Date: 2026-07-25 Commit: Included in this change

### Scope

Restored the required silent-track, duplicate-track, and DTS/FLAC size decisions in the shared final audio pipeline without restoring output-directory discovery or filename-based track guesses.

### Logic Changes

- Final Blu-ray Remux and Encode muxing now analyzes every selected audio track. Remux performs cleanup even when lossless-to-FLAC conversion is disabled; Blu-ray Encode staging still leaves audio untouched and runs cleanup only after video encoding succeeds.
- One `mkvextract` invocation extracts every selected audio track from the source Matroska into the task folder. Analysis and conversion reuse those files, so the large source container is no longer reopened once per track.
- One FFmpeg pass per extracted track calculates full-track `volumedetect` maximum volume and a SHA-256 fingerprint of deterministic 8 kHz PCM. A maximum below -60 dB removes the track as silent. Extraction or analysis failure is explicit, and the required MKVToolNix and FFmpeg executables are checked before work when the source boundary permits it.
- Duplicate comparison is limited to the same source codec family, channel count, and decoded fingerprint. Tracks with different known languages remain separate. A confirmed duplicate removes the later track and retains the earliest source-order track, so later conversion and final `mkvmerge --track-order` construction use one explicit kept-track list.
- The implementation operates on captured Matroska track IDs. It does not scan the output directory, infer ownership from `.track` filenames, or inspect unrelated residual files.
- DTS-family FLAC output now replaces the source only when it is no larger than the extracted DTS. A larger FLAC is deleted and the original DTS remains in its exact position; successful PCM and TrueHD/MLP FLAC output remains FLAC regardless of size.

### Documentation and i18n

- Both README versions explain automatic cleanup, the -60 dB threshold, duplicate boundaries, retained order, terminal reporting, one-pass extraction, full-track analysis time, and the Encode staging boundary.
- Both code-standard versions record automatic cleanup as the explicit documented exception to retaining every selected GUI track and require one-pass selected-audio extraction.
- Added bilingual extraction, analysis, progress, failure, silent-removal, duplicate-removal, and DTS-size-fallback messages.

### Verification

- Added focused coverage for single-command multi-track extraction, silent removal, same-language duplicate removal, different-language and different-channel preservation, retained source order, cleanup with Remux FLAC conversion disabled, Encode staging isolation, DTS/FLAC size fallback, TrueHD/MLP size behavior, analysis parsing, and missing-FFmpeg/mkvextract preflight.
- The complete repository run passed all 188 tests. Python compilation, i18n and split-contract audits, `git diff --check`, and CRLF verification passed.
- A real-tool synthetic Matroska check used two same-language identical FLAC tracks, one different-language identical FLAC track, and one silent FLAC track. One `mkvextract tracks` command extracted all four selected tracks; subsequent FFmpeg commands read only those temporary FLAC files. Analysis removed the later same-language duplicate and the -91 dB silent track, and MKVToolNix verification retained English and Japanese FLAC in the planned order.

### Manual Media Checks Still Required

- Run Remux on a disposable output using a disc with known silent and duplicated tracks. Compare `mkvmerge -J` track order, codec, language, channel count, flags, and delay against the GUI selection, confirming only the documented tracks are removed.
- Repeat with FLAC conversion disabled, and with an Encode task, to verify final cleanup while the Blu-ray staging MKV retains all selected source audio.
- Measure full-track analysis time on a title with several long audio tracks. The source disc is read-only; only the chosen output and task-owned temporary files may be changed.

## New Feature — Application Settings

Date: 2026-07-26 Commit: Included in this change

### Scope

Added a complete application-settings system: versioned configuration, window/UI-state persistence, startup and encoding defaults, editable external tool paths, and a manual GitHub Release update check.

### Structural Changes

- Added `src/core/app_config.py` with frozen preference records, schema validation, source/frozen path resolution, first-run template loading, and atomic sibling-file replacement.
- Added tracked `config.default.json` and ignored the writable root-level `config.json`. Frozen builds package the default template under `_MEIPASS`, while the running application creates and updates `config.json` beside the executable.
- Added a standalone settings dialog with General, Paths, Advanced, and External Tools pages. The External Tools page edits the effective `src/core/settings.py`, validates Python syntax, and saves it atomically.
- Frozen builds package the settings source as a template, seed an editable copy beside the executable, and load it as an override on the next launch.
- Extended the configuration with validated audio, Remux, and Encode preferences. Existing schema-version-1 files without the new sections load with backward-compatible defaults.
- Centralized the built-in x264, x265, and SVT-AV1 preset maps, plus the application-owned version and title.
- Added a settings/state GUI mixin, regenerated the GUI base contract, and removed state that could not distinguish Remux, Encode, and DIY output pages.
- Added immutable `AudioEncodingSettings` to Remux/Encode requests and threaded it through main, SP, direct-audio, and final-mux workflows.
- Added an asynchronous Qt request for GitHub's latest published full Release.

### Behavior Changes

- Clean window close stores Qt window geometry, language, theme, font size, and opacity. Successfully restored geometry bypasses first-run fitting and centering.
- Configured startup page, Series/Movie mode, Remux/Encode output folders, and Encode/Remux defaults initialize visible controls. Tasks continue to capture current visible values instead of rereading configuration.
- Remux, Encode, and DIY retain independent output-folder values during the current session.
- Invalid configuration is reported and kept unchanged. A successful explicit save can replace it; an ordinary close cannot overwrite a failed load.
- Language selectors use native names, and dark-mode tabs have readable text with distinct hover and selected backgrounds.
- Standalone and FFmpeg FLAC levels default to 8 and are independently configurable from 0–8 and 0–12. Standalone FLAC detects logical CPU threads.
- FDK-AAC and Opus value 0 keeps automatic behavior; positive values are explicit kbps targets. The settings page includes bitrate guidance.
- The External Tools page checks active paths, lists missing tools, and points users to the platform setup script.
- Manual update checks read only the GitHub Release `tag_name`, compare numeric versions asynchronously with a 15-second timeout, and never download files. A newer result links to GitHub Releases and reminds the user to copy `config.json` to the new program directory.

### Documentation and i18n

- Updated both README and code-standard versions with configuration placement, first-run behavior, settings boundaries, audio defaults, update checking, and continued visible-GUI authority.
- Added English/Simplified Chinese text for all settings controls, guidance, validation, persistence, external-tool, and update states.

### Verification

- Added focused coverage for configuration creation/loading/validation, persistence and frozen paths, settings-dialog editing, startup initialization, audio command values, external-tool detection, version comparison, manual request start, release linking, and the `config.json` migration reminder.
- The complete repository run passed all 208 tests. Python compilation, i18n and split-contract audits, `git diff --check`, and CRLF verification passed.

### Manual Checks Still Required

- Build and launch the Windows one-folder package from a writable disposable directory. Confirm packaged templates seed `config.json` and editable `src/core/settings.py` files beside the executable.
- Check window geometry on single- and multi-monitor layouts, all settings in both languages, invalid/unwritable configuration handling, and every startup encoder/bit-depth/default combination.
- Temporarily configure a missing external tool and confirm the correct setup script guidance, then restore the path.
- Check updates once offline, once at the current version, and once against a temporarily lower local version. Confirm the dialogs and external link.
- Run short disposable Remux/Encode samples with non-default and automatic audio values, then inspect terminal commands and final Matroska metadata.

## Encoder Toolchain Migration — Official x264/x265

Date: 2026-07-28 Commit: 26dc5fe

### Scope

- Migrated both setup scripts and Docker from third-party encoder forks to the current official upstream x264 and x265 sources while preserving `C:\Software\x264.exe`, `C:\Software\x265.exe`, `/usr/bin/x264`, and `/usr/bin/x265`.
- x264 resolves the latest official `master` revision each time; x265 resolves the latest official stable numeric release tag. Neither encoder is pinned to a version or commit.
- Switched x265 checkout to the official `Multicorewareinc/x265` GitHub repository.

### Removed Paths and Behavior Changes

- Removed the Windows jpsdr/t_mod prebuilt x264 download and the Yuuki-Asuna x265 fork checkout.
- Removed the x265 source-rewriting workaround. The unmodified official source is configured with `CMAKE_POLICY_VERSION_MINIMUM=3.10`; integrations unused by that migration are disabled explicitly.
- Removed the fork-only `--pme` and `--pmode` options from the x265 Extreme preset. No compatibility path remains for those old options.
- Windows compiles official x264 with the MSYS2 UCRT64 toolchain, all supported bit depths/chroma formats, LTO, and the upstream `fprofiled` target. Its post-install capability probe uses the official `--colormatrix` spelling so a valid build is not rejected. Windows x265 remains a static 8/10/12-bit MSVC multilib build.
- Linux builds the dynamically resolved official sources. Docker remains a single Ubuntu 26.04 image and replaces the x265 and x264 build steps at their original corresponding locations. Remote official metadata at each position forms the Docker cache key, so a new encoder revision invalidates only that encoder layer and the layers after it.

### Documentation and Standards

- Updated both README versions and `legal/THIRD_PARTY_NOTICES.md` with the dynamic official-version policy, unchanged executable paths, replacement-in-place guidance, and custom x265 build references.
- Added matching bilingual code standards requiring the latest official software by default, defining Dockerfile as the Ubuntu 26.04 Linux-setup adaptation, and requiring cache-preserving Dockerfile edit placement.

### Verification

- PowerShell parsing and `bash -n` validate the setup scripts; focused regression tests cover dynamic official-source resolution, multilib builds, Docker layer placement, unchanged executable paths, and removed fork-only options.
- Docker is not installed on the verification host, so the image was not built locally. Build it on a Docker host and inspect both version banners and the x265 `8bit+10bit+12bit` output.
- Run each setup script on a disposable supported host, then encode short 8/10-bit x264 and 8/10/12-bit x265 samples, including an HDR10 sample, before publishing binaries.

## HDR10+ Build Environment Preparation

Date: 2026-07-28 Commit: `56ce8bb` (`build(hdr): enable x265 HDR10+ and add hdr10plus_tool`)

### Scope

- Enabled x265's native HDR10+ JSON parser in the final 8-bit multilib CLI while keeping it disabled in the linked 10-bit and 12-bit core libraries to avoid duplicate parser objects.
- Added the latest official `hdr10plus_tool` release to both setup scripts and Docker without adding a local Rust build. Windows uses the official x86_64 MSVC archive; Linux and Docker select the official x86_64 or AArch64 musl archive.
- Added `HDR10PLUS_TOOL_PATH` to shared settings, the External Tools page, the Windows one-folder package, and the existing fixed system layouts: `C:\Software\hdr10plus_tool.exe` and `/usr/bin/hdr10plus_tool`.
- Kept the x265 flag changes in the existing x265 Docker layer and placed the new tool's release layer near the end of the Dockerfile.
- Added the same narrowly scoped compatibility edit to all managed x265 builds: insert the missing `<cstdint>` include in upstream `dynamicHDR10/json11/json11.cpp` before compiling the native HDR10+ parser.
- This change prepares the managed environment only; automatic HDR10+ extraction and x265 command planning remain a separate follow-up.

### Compatibility and Verification

- Upstream release automation builds Linux artifacts for the musl targets with the internal-font feature and no system fontconfig dependency. The official 1.7.1 x86_64 artifact was additionally inspected as a stripped static PIE, so it can run directly on Ubuntu 22.04 without a glibc-version dependency.
- x265 setup verification now requires both the 8/10/12-bit build banner and the native `--dhdr10-info` help entry, causing an older same-version managed build without HDR10+ to be rebuilt. Help text is captured independently because x265 returns a non-zero status after printing it.
- Linux x265 configuration, compilation, linking, library merging, and installation now return immediately on the first failed command instead of continuing with secondary missing-file errors.
- Verification uses the current official x265 4.2 tag and includes a complete 12/10/8-bit multilib CLI build with native HDR10+ enabled.
- PowerShell parsing, `bash -n`, 60 focused build-environment tests, three External Tools settings tests, `git diff --check`, and line-ending checks passed. Docker was unavailable on the verification host, so a complete image build remains a manual check.

## Automatic HDR Metadata and Encode Row Reliability

Date: 2026-07-29 to 2026-08-01 Commit: `bbd8813` (`feat(encode): complete automatic HDR metadata workflow`)

### Source Discovery and Static Metadata

- Completed the automatic HDR path from per-row source discovery through final Matroska verification, together with the row-result and artifact rules needed for long Encode batches.
- Each row probes the media actually loaded by its final VPy: a direct Remux MKV, the task-owned Blu-ray staging MKV, or the Dolby Vision base-layer HEVC prepared for x265. The probe runs after source preparation so it cannot inspect a Blu-ray root, MPLS, or superseded container.
- One FFprobe call reads the first video stream and first frame. First-frame side data is merged without duplicates because static HDR SEI may be absent at stream level. Missing HDR fields remain valid; the probe records the available stream and codec without premature classification.
- Source-probe and metadata-planning failures are non-blocking. Encoding continues with the user's arguments, creates a numbered non-overwriting `<output-name>.hdr-metadata-error.txt`, and reports the warning once after Worker cleanup.
- One parser normalizes range, primaries, transfer, matrix, chroma location, mastering display, and MaxCLL/MaxFALL for all encoders and input types. x264 receives its supported color options plus `--mastering-display` and `--cll`; x265 uses `--master-display` and `--max-cll`; SVT-AV1 receives H.273 values and converted mastering coordinates and physical luminance.
- Visible manual parameters remain authoritative. A manual option suppresses only its automatic counterpart; x264 `--fullrange` also suppresses range, while x265 `--video-signal-type-preset` suppresses all automatic color/static-HDR options. The program does not infer `--hdr10` or `--hdr10-opt`, and skips malformed or unsupported individual values.
- After the final VPy is prepared, output 0's first, middle, and last frames are sampled. Stable VapourSynth range, primaries, transfer, matrix, and chroma properties override source values; missing properties fall back to FFprobe. Inconsistent samples fail only that row.
- A VPy primaries or transfer change drops source mastering-display/CLL data and disables Dolby Vision preservation so stale metadata is not attached to changed pictures. Other VPy probe failures retain the source snapshot through the warning path.

### HDR10+, Dolby Vision, and x265 Capability Compatibility

- ST 2094-40 activates automatic HDR10+ handling for x265 10/12-bit output. `hdr10plus_tool` extracts validated JSON whose frame count and source frame rate must match the VPy timeline. Manual `--dhdr10-info` remains authoritative.
- The actual configured or bundled x265 is probed for `--dhdr10-info`, `--dolby-vision-profile`, and `--dolby-vision-rpu`. Results are cached by normalized path, size, and modification time, so replacing a custom build invalidates the cache without relying on a version string.
- The External Tools settings check reuses that probe: `hdr10plus_tool` is required only when x265 advertises `--dhdr10-info`, and `dovi_tool` only when both Dolby Vision input options are present. Builds without the corresponding capability do not produce a missing-helper warning.
- Native arguments are passed only when advertised. Missing or unverified native HDR10+ uses verified, atomic `hdr10plus_tool` post-injection; Dolby Vision uses checked `dovi_tool` injection. An active RPU is verified again after HDR10+ injection, and a failed HDR10+ replacement leaves the original encoded stream untouched.
- Native Dolby Vision writing requires x265 10/12-bit output plus both existing VBV options and mastering-display metadata. The program never invents VBV values. Without those prerequisites, the extracted Profile 8.1 RPU is injected after encoding.
- HDR10+ and Dolby Vision share one x265 encode only when both native paths and all Dolby Vision prerequisites exist. Both metadata sets are checked after the last injection and before muxing. x264 and x265 8-bit reject requested Dolby Vision; SVT-AV1 continues without it because the current toolchain cannot author AV1 Profile 10.
- Managed x265 enables `ENABLE_HDR10_PLUS` in every linked core and advertises both Dolby Vision inputs. Its marker replaces older same-version managed builds missing those capabilities, while runtime probing preserves compatibility with independently compiled binaries.
- Extraction, timeline, or verification failure keeps the normal static-HDR encode and retains useful non-empty JSON/RPU artifacts under the row policy. Verified temporary metadata is removed only after successful final muxing.

### Final Verification and Row Reliability

- After the formal MKV is published, FFprobe compares only static fields supplied automatically; manual GUI values are not judged against source metadata. Active HDR10+ is rechecked on the MKV, and active Dolby Vision must report Profile 8 with an RPU frame count matching VPy output.
- A final-container metadata mismatch retains the MKV, aggregates all failures into one non-overwriting HDR report and row warning, marks the row complete with warnings, and lets later rows continue. Failed encoding, broken intermediates, and failed final muxing remain row failures.
- Every row records source, planned output, status, warnings, report path, and retained artifacts. After request-wide preflight, encoder, Dolby Vision, copy, audio-conversion, and final-mux failures are isolated to the affected row and create a numbered `<output-name>.encode-error.txt`; later visible rows continue.
- Elementary streams use collision-resistant `.partial.<id>` names. Non-empty streams, partial containers, audio work files, HDR10+ JSON, RPU data, and partial injected streams survive row failure or cancellation and are listed in the report. Zero-byte files are removed; successful rows clean only their own artifacts.
- Cancellation still stops all remaining rows and does not become an ordinary failure. Unsafe request-wide conditions still stop before execution. Blu-ray staging remains when any row fails, and the GUI presents one aggregate result only after Worker cleanup.

### Redundant or Conflicting Paths Removed

- Reused one actual-source probe, parser/planner, HDR10+ verifier, Dolby Vision extractor, warning writer, and row outcome model. Separate per-input metadata paths, duplicate dynamic-metadata command paths, and the first draft's reverse CLI-mapping table were removed or not retained.
- Removed delete-on-encoder-failure and unconditional Dolby Vision cleanup. Row exceptions now use one result/report boundary, while cancellation and request-wide safety remain explicit batch stops.
- Final static, HDR10+, and Dolby Vision failures share one warning/report. Checks before and after injection or final mux remain separate because they validate different artifacts.

### Documentation and Verification

- Synchronized both README versions, relevant Wiki pages, and bilingual i18n for discovery, planning, dynamic metadata, row outcomes, reports, and final verification.
- Focused coverage includes source selection and probe failure, encoder mappings and manual precedence, VPy changes, row continuation/cancellation and artifact retention, native and post-injected HDR10+/Dolby Vision, custom-x265 and settings-path capability checks, and final-container warnings. The final repository run passed all 240 tests; Python compilation, i18n and split-contract audits, diff checks, and line-ending checks passed.
- Real-tool checks wrote BT.2020/PQ metadata with current x264, x265, and SVT-AV1; probed a three-frame VapourSynth R57 script; rejected an older x265 that omitted HDR10+; and confirmed the rebuilt x265 wrote nine HDR10+ and nine Profile 8 RPU frames into one stream.
- An official 259-frame fixture verified post-injection without losing Profile 8 RPU data. Its final MKV passed static HDR, HDR10+, Dolby Vision Profile 8, and 259-frame RPU verification together.

### Manual Media Checks Still Required

- Run short GUI Encodes from representative Remux, Blu-ray, and Dolby Vision sources; confirm actual-source reporting, final static signaling for each encoder, and manual-parameter precedence.
- Use disposable VPys that change primaries/transfer and vary sampled properties; confirm stale metadata removal, row-local failure for inconsistent samples, and later-row continuation.
- Exercise HDR10+, Dolby Vision, and combined output with and without native VBV prerequisites. Repeat with a disposable custom x265 lacking native dynamic-metadata options, then restore the intended binary.
- Deliberately fail source probing, planning, final verification, encoding, injection, audio/final muxing, and one multi-row cancellation. Inspect retained outputs/artifacts, numbered reports, Blu-ray staging, later-row behavior, and the single post-cleanup summary.

## Settings-Driven Linux Setup and Aligned Docker Tool Placement

Date: 2026-08-01 Commit: `c2552ad` (`feat(setup): install Linux tools at configured paths`)

### Scope and Logic Changes

- Linux setup now loads all managed executable and VapourSynth plugin destinations from `src/core/settings.py` after Python is available, validates the complete path set, and verifies every configured tool before reporting success.
- Source-built and downloaded tools install at their configured destinations. FFmpeg, FFprobe, and MKVToolNix executables supplied by packages are copied to their configured destinations after installation.
- Docker installs every managed tool directly at the default Docker path declared by the Linux branch of `settings.py`. Existing build sections remain authoritative; FLAC is now copied from its `/usr/local` build prefix to the configured `/usr/bin/flac` destination within the FLAC section.
- Corrected the Linux tsMuxer setting name from the unused `TSMUXER_PATH` variant to `TS_MUXER_PATH`; the settings page and runtime fallback now use the single canonical name.

### Redundant or Conflicting Paths Removed

- Removed hard-coded destinations from Linux setup for x264, x265, SVT-AV1, fdkaac, FLAC, tsMuxer, dovi_tool, hdr10plus_tool, truehdd, vspipe, vsedit, and the VapourSynth plugin directory.
- Removed the Linux-only tsMuxer setting-name branch and the service compatibility lookup for the misspelled variable.
- Removed obsolete environment-variable examples that repeated the old fixed Linux paths at the end of the setup script.

### Documentation, Verification, and Deferred Work

- README behavior remains unchanged because the documented paths were already the defaults. Updated both code-standard versions; no user-visible application text or i18n catalog entry changed.
- `bash -n setup_linux_environment.sh`, 11 focused setup/source-integrity tests, and all 241 repository tests passed. `git diff --check` and final line-ending checks are part of this change's final verification.
- A real Linux setup run with temporary custom paths and a complete Docker image build remain manual checks; both write installed tools to the configured destinations and should be run only on a disposable host or image. No implementation work is deferred.

## Same-Frame Encode Comparison Images

Date: 2026-08-01 Commit: `f632d85` (`feat(encode): add same-frame comparison images`)

### Scope and Logic Changes

- Swapped the Encode-page positions of the lossless-audio selector and getnative checkbox while keeping them on separate rows. Added a default-enabled **Output comparison images** checkbox immediately after getnative and a matching Advanced-setting preference.
- The current checkbox value is captured in `EncodeSettings`. After each video output succeeds, Encode determines the midpoint of the frame range shared by the source and encoded files, then invokes FFmpeg twice with the same zero-based frame-selection expression.
- Each pair is written under `<selected output>/<source folder name>/Compare` as `NNN-output-fNNNNNN-source.png` and `NNN-output-fNNNNNN-encoded.png`. Output stems are limited to 40 characters and row prefixes keep names distinct without creating per-file folders.
- Valid comparison pairs are reusable for resumable Remux-source Encode. A media-specific screenshot failure is reported as a row warning and does not delete the successfully encoded video.

### Validation and Documentation

- Comparison-image preflight requires both configured FFmpeg and FFprobe executables. Automated coverage verifies saved defaults, GUI row placement, request capture, actual output-directory placement, paired filenames, and identical frame-number filters without timestamp seeking.
- Updated both README versions, the Simplified Chinese translation catalog, and both code-standard versions. No obsolete compatibility path was retained.
- Focused configuration, Encode workflow, worker-boundary, i18n, and split-contract checks passed, as did all 242 repository tests. A live FFmpeg check extracted frame 5 from two losslessly equivalent 10-frame files with the production filter and produced byte-identical PNGs; final diff and line-ending checks also passed.
- A real-media Encode remains a manual check: use a disposable output directory, verify the two PNGs show the same source/encoded frame, and inspect SDR and HDR screenshot appearance under the generated `Compare` folder.

## Duration-Adaptive Automatic Black-Border Cropping

Date: 2026-08-01 Commit: `7d80a4d` (`feat(encode): add automatic black-border cropping`)

### Detection and VapourSynth Integration

- Added an opt-in Encode checkbox and matching Advanced default. Every enabled batch reports that automatic black-border analysis is heuristic and that the encoded picture must be checked.
- Each row probes video dimensions and duration, then performs stratified pseudo-random FFmpeg input seeks without writing screenshots. The sample count is one point per 150 seconds, clamped to 4–24, and each point decodes three nearby frames for `cropdetect`.
- Valid detected active rectangles are combined by union, producing one even-aligned fixed crop that cannot remove pixels used by any sampled frame. Changing borders therefore reduce or eliminate the crop rather than creating time-varying output dimensions.
- A managed `src8.std.Crop(...)` block is inserted before downstream processing in the row's VPy. Repeated rows replace the block, disabling the option removes it, and scripts without a known safe clip boundary fail explicitly.

### Dynamic HDR Metadata

- Dolby Vision preparation now extracts the converted profile 8.1 RPU to a source artifact, exports its L5 editor configuration, subtracts the physical crop from every active-area preset, writes a task-owned edited RPU, and verifies that it remains profile 8.
- The same edited RPU path is supplied to native x265 Dolby Vision writing and to the existing verified post-injection fallback. A manual `--dolby-vision-rpu` is rejected when a nonzero automatic crop is active because the program cannot safely rewrite an externally owned RPU.
- HDR10+ metadata remains on the existing extraction/native-or-injection path without an additional crop-specific prompt.

### Documentation, Verification, and Manual Checks

- Updated both README versions, the Encode/VapourSynth, Dolby Vision, and developer Wiki pages, bilingual i18n, and configuration/GUI contracts.
- Focused tests cover adaptive counts, deterministic stratified timestamps, fast-seek command construction, conservative rectangle union, managed VPy replacement/removal, saved GUI settings, Dolby Vision L5 preset edits, and the processed RPU path used by native x265.
- All 252 repository tests passed, together with Python compilation, i18n and split-contract checks. A real FFmpeg smoke test generated a 320x240 source with 30-pixel top/bottom bars and the production detector returned the expected 320x180 active picture.
- A real-media check remains required: test short and feature-length constant-border, variable-border, dark-scene, HDR10+, and Dolby Vision sources; inspect reported margins and output dimensions; and verify the final Dolby Vision RPU with `dovi_tool`.

## Read-Only Built-In and User-Defined Encode Presets

Date: 2026-08-01 Commit: `d41ac01`

### Configuration and Preset Ownership

- Removed the built-in `Custom` entry. `src/core/encode_presets.py` now owns only the four read-only built-in parameter sets for each encoder, while typed user presets carry an encoder, editable name, and editable parameter string.
- Application configuration no longer stores a separate default parameter string. It stores only the selected preset name and actual user-defined preset entries; built-in names and parameters are never copied into `config.json`.
- Existing configurations retain meaningful edits: a legacy `Custom` selection or a built-in preset whose saved parameters differ from the current built-in value is migrated into a selected user preset. Matching legacy built-in parameters are discarded as redundant.
- Configuration validation rejects empty user names, duplicate names within one encoder, built-in-name collisions, unsupported encoder ownership, and a selected default that does not exist for the selected encoder.

### GUI Behavior

- The Encode-page preset combo is rebuilt from the current encoder's built-in and user-defined presets. Changing encoders removes presets owned by other encoders; changing a preset fills the parameter field, but directly editing that field no longer changes the selected preset name.
- Advanced settings replaces the multi-line default-parameter editor with a compact preset manager: one preset selector, Add/Delete buttons, one name line, and one parameter line. Built-in entries can be inspected but their fields are read-only and Delete is disabled; user entries can be added, renamed, edited, and deleted.
- The startup preset resolves its current parameters from the selected built-in or user preset. Saving settings refreshes the available Encode-page preset names without overwriting the current session's visible parameter string.

### Redundant Paths Removed, Documentation, and Verification

- Removed automatic switching to `Custom`, the empty `Custom` parameter entries duplicated across three encoders, the editable default-parameter control, and persisted `preset_parameters` from newly saved configuration.
- Synchronized both README versions, the Encode/VapourSynth Wiki, bilingual code standards, and i18n. Focused configuration and GUI tests cover persistence, legacy migration, encoder filtering, built-in protection, startup resolution, and stable selection during direct parameter edits.
- All 256 repository tests passed together with Python compilation, i18n, and split-contract checks. An offscreen Advanced-settings render confirmed the compact one-line name/parameter layout and enabled-state distinctions.
- A short real-media Encode with one built-in and one user-defined preset remains a manual check. It writes normal encoded outputs, so use a disposable output directory and verify the emitted encoder command matches the visible parameter field.

## Automatic Getnative Analysis and Kernel Fidelity

Date: 2026-08-02 Commit: a5fa237

### Execution and Detection Corrections

- Retained the split runtime required by the application's system Python and portable Python 3.13 VapourSynth: the system-side module owns curve and multi-frame ranking, while `getnative.vpy` owns image loading, descale/rescale evaluation, and metric collection under `vspipe`.
- RGB sample PNGs now follow the upstream BT.709 RGB-to-luma conversion before becoming 32-bit `GRAYS`. The previous path selected RGB plane 0 directly, so it measured the red channel rather than image luminance when L-SMASH loaded FFmpeg PNGs as `RGB24`.
- The prioritized scan still reports all 16 configured kernels. The first three priority kernels always receive a fine scan; later kernels skip that scan only when their comparable half-size coarse score is clearly weaker. Invalid or incomplete curves cannot win a kernel or affect the global best.
- Kernel consensus requires the configured number of complete, valid curves within a real 2-pixel window and cannot stop before `min_kernels`. The automatic Encode caller attempts all 16 kernels and streams even the explicitly skipped screen results.
- Winner verification still exposes the strict decreasing-ratio diagnostic, but automatic ranking uses the established permissive curve-valid flag so scarce usable samples are not discarded. Multi-frame aggregation groups rounded heights and ranks each group by the top three `min(score, 2) × normalized_height⁴` weights. The score saturation keeps a low-noise false notch from overwhelming an otherwise strong group while still allowing a high-resolution singleton to win when usable samples are sparse.
- Curve selection once again uses Infiziert90/getnative's adjacent-height error drop as its primary notch signal and returns the directly comparable `previous_error / current_error` ratio as the cross-frame score. The prior smoothed-valley floor remains only as a broad-notch fallback; 540p, post-1040p, local-oscillation, and unstable-tail exclusions apply before either result can win.
- The confirmed 535p-through-545p exclusion remains mandatory across primary, fallback, and segment-refinement selection, and candidates above 1040p are now unconditionally rejected. The existing oscillating-tail suppression remains active below that boundary; genuinely native 540p material remains a manual VPy case.

### Runtime Application, Performance, and Ownership

- Generated Encode VPy files now apply the exact detected kernel: all eight Bicubic parameter pairs, Lanczos taps 2–5, Bilinear, and Spline16/36/64. The previous template fixed every Lanczos result to taps 3, fixed every Bicubic result to b/c 1/3, and sent Spline results through the Bicubic branch.
- Each sample's VapourSynth executor uses one frame worker. Each incremental analysis round may launch up to 20 sample processes, capped by the logical CPU count and available physical memory at a fixed 800 MiB budget per sample after a system reserve. Extraction starts with only the current round rather than 100 frames up front, and expands toward the 100-sample safety ceiling only while the usable-curve target is unmet.
- All 16 two-stage kernel scans for one sample now share one VSPipe lifecycle. A JSONL progress sidecar reports every completed kernel immediately, while the parent consumes completed sample futures as they arrive rather than buffering them until every process in the round exits.
- The broad step-4 kernel screen uses a centered half-size crop before a full-frame ±20p fine scan. The winner is then rechecked by a full-frame step-4 curve and another full-frame ±20p 1p scan instead of a 627-point full-resolution curve; VapourSynth's frame cache is capped at 256 MiB and numerical-library worker pools stay at one thread.
- FFmpeg sample extraction now uses checked argument-list commands and round-specific filenames. L-SMASH image loading disables persistent indexes, while task-owned sample and debug directories are removed by exact path.
- Removed the unused runtime VPy creator and the broad cleanup routine that recursively deleted configured debug roots and matching current-directory files regardless of task ownership.

### Documentation, Verification, and Manual Checks

- Updated both README versions, the Encode/VapourSynth Wiki, both code-standard versions, and the Simplified Chinese i18n catalog. Added focused regression coverage for kernel minimums, complete-curve consensus, permissive frame acceptance, empirical multi-frame ranking, the 540p and post-1040p exclusions, the 20-process cap, exact debug cleanup, RGB-luma loading, and exact VPy kernel application.
- All 272 repository tests passed together with Python compilation, i18n and split-contract checks. Portable Python 3.13/VSPipe smoke tests returned all 16 unique kernels, streamed per-kernel progress, and reproduced the expected 892p adjacent-error notch from an FFmpeg-generated RGB PNG through the production split boundary.
- Three complete 20-sample runs used `Cyberpunk Edgerunners` Disc 1 `00000.m2ts`. The first full-frame-coarse pass took 1661.14 seconds and exposed the smoothed-valley 887p defect; the half-size coarse pass took 946.78 seconds, reducing wall time by 42.99%, and retained 19 usable samples with about 17.3 GiB peak total worker memory in the worst full-frame phase. The final upstream-ratio run took 963.26 seconds; replaying its unchanged 19 final curves through the finalized saturated multi-frame weight selected the eight-sample 892p group, Bilinear, and confidence 3.556979.
  Five remains only the minimum required before skipping another round: every usable result from the already-launched 20-sample round is retained.
- A complete 20-sample run on `2.5 Dimensional Seduction` Vol.1 `00003.m2ts` finished in 731.79 seconds and selected the expected 900p with Spline16. All 320 kernel events were emitted, eight clearly weaker kernels skipped their fine scan, and 19 curves were usable: 15 resolved exactly to 900p, with no systematic 5p offset. Peak combined Python/VSPipe working set was 15.33 GiB; the single-VSPipe transient maximum was 1014.8 MiB, while observed final-verification processes stayed near 380–400 MiB.
  Isolated measurements put the 16-kernel and final-verification peaks at 494.1 MiB and 412.6 MiB respectively.

## Cross-Platform Default VPy Source and Rescale Safety

Date: 2026-08-02 Commit: e221b28

### Source and Plugin Corrections

- Linux setup now captures the complete `ldd -r` report before checking unresolved symbols. The previous `pipefail` plus `grep -q` pipeline could turn a successful match into SIGPIPE status and incorrectly skip the L-SMASH-Works rebuild. FFmpeg 4.x index-access compatibility remains version-gated.
- Linux FLAC setup now checks the source-owned `/usr/local/bin/flac` before the configured runtime path and synchronizes a current source build to that configured path. A stale distribution binary can no longer cause a redundant rebuild or hide the installed source version.
- Generated default scripts load configured plugins before importing `mvsfunc`, use only L-SMASH with a hashed index in the system temporary directory, and contain no source-reader `try`/`except` fallback. The obsolete FFMS2 path was removed from both the generated script and getnative image loading.
- Both Windows and Linux now use `placebo.Deband`. The Windows installer copies `libvs_placebo.dll` from the same verified AmusementClub/tools archive as VSEdit, scripts, and the other required plugins, and verifies the `placebo` namespace in that shared component.

### Default Processing and Preset Changes

- The generated script rejects field-based input explicitly instead of applying a progressive restoration chain to interlaced video. Native inverse scaling now descales only luma, resizes chroma with explicit Blu-ray left chroma location, and uses a reconstruction-difference mask to restore all original YUV planes over credits and other final-resolution composites.
- Advanced settings initialize a new Encode VPy-processing row, while task launch snapshots its visible denoise (`0.0`–`3.0`, default `0.6`), dehalo (`0.0`–`1.0`, default `0.0`), dering (`0.0`–`1.0`, default `0.0`), deband (`0.0`–`1.0`, default `0.5`), and anti-aliasing (`0.0`–`1.0`, default `0.5`) values through configuration, request, service, preview, and the generated script. Defect-specific dehalo and dering start disabled; deband and EEDI2 anti-aliasing now start at the literal blend midpoint and skip their work at `0`.
  Deband restores multi-plane edge/detail regions through a softened Prewitt mask, and the EEDI2 result is now limited in the correct direction toward the source luma. Custom scripts are changed only when they expose the corresponding top-level numeric assignment.
- The old fixed whole-chain `NLMeans h=3` reference was replaced by spatial luma-only NLMeans with a strong-edge mask and pixel-change limiting. Conservative abcxyz-derived dehalo and MinBlur/HQDering-derived ring-band processing use only the already-required `std`, `rgvs`, `nlm_ispc`, and `mvsfunc` components, so no additional plugin was introduced.
- x264 built-in presets no longer force Level 4.1, allowing their configured reference-frame counts to select a conforming level. SVT-AV1 presets no longer request synthetic film grain by default.

### Documentation and Verification

- Synchronized both README versions, the Encode/VapourSynth Wiki, both code-standard versions, and focused setup/default-VPy regression tests. The Wiki now documents the adjustable restoration stages, distinguishes true interlace, telecine, and mixed cadence, records custom QTGMC/IVTC starting points, and explains that final-resolution text protection is a reconstruction-difference mask rather than OCR.
- Windows, Ubuntu 22.04, and Ubuntu 26.04 each rendered a generated 900p Bicubic default VPy frame using L-SMASH and placebo with no generated `try`/`except`, FFMS2, or neo_f3kdb path. Ubuntu 22.04 also rebuilt and loaded the formerly broken L-SMASH-Works plugin with no unresolved symbols.
- The FLAC selector chose `/usr/local/bin/flac` 1.5.0 on Ubuntu 22.04 and correctly fell back to `/usr/bin/flac` 1.5.0 on Ubuntu 26.04. The installed Windows `libvs_placebo.dll` matched the extracted AmusementClub/tools file byte-for-byte (SHA-256 `A001EC26EFF87E5261E9438B9CBA0ADB176C2B6E210F7CBCD2E6D0F1A8F6F80E`) and evaluated the generated script's exact 16-bit Deband call successfully.
- All 283 repository tests passed together with Python compilation, i18n, split-contract, PowerShell-parser, shell-syntax, diff, and line-ending checks. Windows additionally rendered all 16 getnative kernels and verified the field-based rejection path; the revised adaptive deband and anti-aliasing post-filter also produced a YUV420P16 smoke frame in the managed VapourSynth environment.

## Full-Frame Encode Corruption Detection

Date: 2026-08-03 Commit: deaa198 (`feat(encode): add full-frame corruption detection`)

### Scope and Logic Changes

- Added the opt-in **Check corrupted frames** control immediately after comparison-image output, including its Advanced-page default. Each encode task snapshots the selected value so batch jobs do not observe later GUI changes.
- After the final MKV passes metadata verification, the workflow reruns the exact encode VPy source and compares every common frame against the completed video with FFmpeg PSNR. It also checks source, packet, and compared-frame counts plus decoder error markers, then writes a deterministic JSON report under `FrameCheck` with a `pass`, `suspect`, `fail`, or `error` status. A non-passing check retains the completed output, reports a warning, and allows the remaining batch to continue.
- Added the configuration parameters `encode.frame_check_luma_psnr_threshold_db` (default `30.0`) and `encode.frame_check_chroma_psnr_threshold_db` (default `40.0`), each limited to `0.0`–`100.0`. U and V use the shared chroma threshold. Both values are editable under Settings > Advanced > Default encode settings, remain absent from the Encode page, participate in Restore Defaults, and are recorded in each report.

### Redundant or Conflicting Paths Removed

- Kept a single full-frame implementation: no sampled or quick-check mode, duplicate UI-only detector, or separately generated reference pipeline was added.
- PSNR classification no longer relies on an implicit chroma offset from one threshold; the task carries the independently configured luma and chroma values through request, service, workflow, detector, and report boundaries.
- Detector scratch files remain task-local and temporary; only the final JSON report is retained beside the output artifacts.

### Documentation and Verification

- Updated both README versions with measured comparison-image timing and both Encode/VapourSynth Wiki versions with the full-check sequence, report interpretation, Settings-page thresholds, limitations, and measured runtime guidance.
- The 1080p sample checked 1,248 frames in about 127 seconds (`2.4×` its 52-second duration). The cropped 2160p Dolby Vision sample checked 816 frames in about 248 seconds (`7.3×` its 34-second duration). Both reports passed. Their comparison-image stages took about 36 seconds (`0.7×`) and 80 seconds (`2.4×`) respectively.
- Focused configuration, workflow, and detector coverage verifies independent threshold transport, report classification, count mismatches, decode failures, and deterministic report output. The full repository suite, Python compilation, i18n, split-contract, diff, and line-ending checks were also run before the feature commit.

### Deferred Items

- The detector is intentionally based on complete decode, frame counts, decoder diagnostics, and per-plane PSNR. It does not attempt semantic artifact recognition, add per-task threshold controls to the Encode page, or provide a quick/sample mode.

## Post-Refactor Test Suite Consolidation

Date: 2026-08-08 Commit: `8e5551a`

### Scope and Removal Criteria

- Re-audited the suite against the completed refactoring history and the current rule that new automated coverage is reserved for critical changes and error-prone behavior.
- Removed 56 tests and 1,046 net test lines whose only purpose was to freeze a temporary implementation detail, prove that a completed migration artifact remained absent, match documentation wording, inspect visual styling or progress text, or repeat a repository check already owned by another focused test or validation tool.
- Consolidated the 55 Windows setup tests into 10 safety and capability contracts covering elevation and platform gates, temporary-file and download safety, complete staged component registration, official dynamic sources, encoder bit-depth/HDR support, checked native builds, conditional MSYS2 behavior, the portable VapourSynth runtime, packaged tools/notices, and PowerShell syntax.
- Removed obsolete Phase 1 sentinels for the deleted global configuration and misspelled Linux setting, plus low-value assertions for the notices widget implementation, GUI tab/index mechanics, stylesheet literals, getnative progress formatting, encoder-command echo formatting, and duplicated bilingual documentation text.
- Updated the Docker HDR10+ cache-position assertion from the superseded `releases/latest` endpoint to the current official tag-list cache key; the test still protects tool placement and the Ubuntu 26.04 single-stage build contract.

### Retained Critical Coverage

- Kept GUI request snapshots, worker/service ownership, output collision and overwrite prevention, exact visible names/order/tracks/languages, row-local and request-wide failure behavior, SP scan races, resumable Encode boundaries, and task-owned cleanup checks.
- Kept transport/subtitle parsers, audio and Dolby Vision processing, HDR metadata, full-frame verification, getnative ranking, crop calculation, configuration migration and atomic persistence, and other media algorithms where small changes can silently corrupt output.
- Kept setup checks that protect destructive filesystem boundaries, download authenticity, official source ownership, required tool registration, compiler capabilities, runtime packaging, and script parseability. Static i18n and split-contract tests remain in the concentrated suite because they enforce repository-wide source boundaries rather than historical implementation details.

### Product Behavior, Documentation, and Verification

- No production source or product behavior changed. README, i18n, and code standards therefore required no update; this bilingual history entry records the major test-maintenance change.
- The resulting suite contains 240 focused tests. All 240 passed, together with Python compilation, i18n and split-contract checks, `git diff --check`, and CRLF verification.
- No real-media check is required because the change modifies only automated test coverage and does not write or execute production media workflows.

## Main MPLS PID Selection Contract

Date: 2026-08-25

### Contract and Command Planning

- Replaced the main-playlist and MPLS-backed SP GUI contracts based on first-play-item stream indexes with track-type/MPEG-PID selections read directly from `mkvmerge` MPLS identification. GUI row order and displayed mkvmerge track IDs are no longer persisted as execution inputs.
- MPLS PID selections now travel in the `RemuxRequest` snapshot and the canonical `RemuxMainJob.track_pids` / `SpJob.track_pids` fields. The Service resolves the cached MPLS PID-to-track-ID reference in identify order and uses that reference to build `-a` and `-s`; MKV and no-MPLS single-M2TS SP selections keep their source-local track-ID contract, with languages read from the matching CLPI.
- Main/SP language correction, output-track verification, linked-SP PID ownership, and fallback variants consume the same PID slots instead of reconstructing selections from the first M2TS. Image extraction remains outside the mux-track contract.

### Preflight and Fallback Routing

- Before any direct main or SP MPLS muxing starts, the command's `--split parts:` ranges are projected onto the MPLS timeline. Only overlapping M2TS files are identified, with millisecond boundary tolerance matching mkvmerge timecodes.
- Every selected `(track type, PID)` must have a direct mkvmerge mapping on the MPLS and each included M2TS, and every M2TS-local ID must equal the MPLS reference ID. Missing or changed mappings enter the existing PID-aligned fallback before the long direct mux runs. Clips outside the command ranges are ignored; an absent unselected track is harmless only while it does not renumber a selected PID's local ID.
- Centralized reusable MPLS identify rows, PID maps, command-scoped play-item selection, and Dolby Vision PID-slot filtering. Identify results are cached by normalized path, size, and modification time so GUI display, command planning, and preflight share one stable reference without repeated scans.

### Verification

- Existing Remux, SP, Encode-boundary, configuration, helper, and static-contract suites passed without modifying test files, together with Python compilation, i18n, split-contract, diff, and CRLF checks.
- Real-media read-only checks used `Frieren Beyond Journeys End S02` Vol.1 and Vol.3 `00002.mpls`. A Vol.1 single-episode parts range selected only `00002.m2ts` and stayed on direct mux; over the complete playlist, the absent unselected commentary PID `0x1101` on `00003.m2ts` through `00005.m2ts` shifts the selected PGS PID `0x1200` from MPLS track ID 3 to M2TS track ID 2 and therefore enters fallback. Vol.3 likewise detected selected PGS PID `0x1200` changing from MPLS track ID 4 to M2TS track ID 2 before muxing.

## Lossless Audio Conversion Contract

Date: 2026-09-02

### Classification and User Controls

- Centralized the lossless classifier around PCM, TrueHD/MLP, FLAC, and DTS-HD Master Audio. DTS core and DTS-HD High Resolution Audio are now explicitly excluded even when they share the DTS codec-ID family.
- Added a disabled-by-default Advanced preference for converting DTS:X and TrueHD Atmos during Remux because FLAC cannot store their object metadata.
- Added a configurable audio duration-loss fallback threshold under Advanced, from 0.1 to 60 seconds and defaulting to 1 second.

### Conversion and Fallback Changes

- Removed the separate TrueHD decoder dependency from runtime configuration, Windows and Linux setup, Docker packaging, frozen-build tool checks, and third-party notice generation. FFmpeg now owns TrueHD and DTS decoding.
- Removed the DTS/FLAC size fallback. Decode or encode failure keeps the source; successful FLAC is checked only for duration, using the configured threshold.
- Replaced per-track Matroska extraction with one FFprobe snapshot and one multi-output FFmpeg decode to Wave64. BDMV-derived workflows use 24-bit PCM, while arbitrary Matroska inputs use 32-bit PCM. Analysis and conversion reuse these files.
- FLAC output follows detected 16-, 24-, or 32-bit effective depth. FFmpeg handles 16/24-bit output; true 32-bit output requires the standalone encoder.
- Failed batch extraction retries each track separately. A track that still fails remains selected and is excluded from analysis and conversion. Standalone FLAC SP output now shares the mux conversion and validation implementation; the redundant path and service stub were removed.

### Documentation and Verification

- Updated bilingual user, design, format, development, configuration, translation, setup, and legal documentation.
- Reused existing test modules and added only focused extraction-recovery and effective-depth cases. All 251 tests and static checks passed; local smoke tests produced matching FLAC depths for `[16, 24, 32]` inputs.

## MPLS Track Selection and Execution-Time Mapping

Date: 2026-09-02

### Contract and Removed Paths

- Replaced the MPLS **Edit Tracks** source with the playlist's first-PlayItem STN. Loading no longer runs `mkvmerge --identify`, supplements missing rows from the first M2TS, or exposes transient mkvmerge track IDs in that dialog; disc-title language preference also comes from STN instead of identifying the first M2TS twice.
- Consolidated STN track metadata in `MPLS.get_tracks_info()`, sorted the returned rows by PID, and removed `Chapter.get_pid_to_language()` so `Chapter` remains focused on timing and chapter marks.
- Main Remux commands now retain `{video_opts}`, `{audio_opts}`, and `{sub_opts}`. Explicit `-d`/`-a`/`-s` and corresponding no-track flags in an edited main command are removed; the captured **Edit Tracks** PID selection is the sole source for those selectors.
- Removed the fallback path that parsed audio or subtitle IDs back out of the editable command, together with the legacy MPLS fallback adapter that reconstructed a selection from first-M2TS track indexes. Main and fallback muxing now require the same captured PID selection.

### Execution and Fallback Routing

- Main Remux identifies the MPLS only after execution begins and reuses that result to resolve all three selector placeholders. If any selected PID is missing from the MPLS identification, direct muxing is skipped before per-M2TS checks; a complete mapping continues through the existing command-range and per-M2TS consistency checks.
- Single-M2TS SP discovery and selection retain their source-local track-ID behavior. MPLS-backed SP selection now uses the same direct STN rows as main-playlist selection.

### Documentation and Verification

- Synchronized both README versions, both code-standard versions, the media-pipeline design notes, and the bilingual developer guide. The code standards record the confirmed main-command selector exception to the otherwise authoritative editable-command rule.
- Added focused coverage for direct STN track rows, placeholder normalization without identify, execution-time PID-to-track-ID resolution, and STN-based disc-title language selection. After removing the obsolete first-M2TS visibility test, all 254 repository tests passed together with the static checks.
- A read-only check of the reported `00054.mpls` returned both HEVC PIDs, all six audio PIDs, and all seven PGS PIDs directly from STN, including the two PGS rows omitted by the observed mkvmerge identification. A full real-media Remux remains the final manual check.

## PlayItem Logical Tracks and Sparse Matroska Remux

Date: 2026-09-03

### Selection and Compatibility Contract

- Replaced the first-PlayItem-only STN model with logical tracks aggregated from every PlayItem. The same STN category and ordinal Stream Number is one logical track; each occurrence may use another PID, and a missing occurrence is a timeline gap rather than a missing stream to synthesize.
- **Edit Tracks** remains MPLS-only during disc loading and sorts rows by the first occurrence PID. It now presents the logical-track name, all distinct PIDs, and a concise state with a per-PlayItem PID/language tooltip. It uses the first explicit non-`und` language, reports later language transitions without changing identity or defaults, and disables the entire row when MPLS codec or presentation parameters change in a way that cannot be represented by one stable Matroska track.
- At execution, the internal M2TS parser checks every declared occurrence against its PlayItem M2TS PAT/PMT. By default, a missing declared PID or conflicting transport stream type aborts that output because the GUI-selected logical track cannot be retained; the job never continues with a silently reduced selection. An STN gap remains selected as a sparse interval and does not trigger replacement-track generation.

### Direct Mux and Fallback Changes

- MKVToolNix identification remains deferred until execution. Direct MPLS muxing is used only when the MPLS and every PlayItem M2TS expose a consistent local track-ID mapping for all retained logical-track occurrences; a PID change is valid when it preserves that mapping, while a gap or omitted mapping enters fallback.
- Rebuilt fallback around per-PlayItem occurrences instead of one reference PID layout. Each part contains only the selected occurrences declared for that PlayItem; MKVToolNix is tried first, and tsMuxer recovers only a declared PID omitted by MKVToolNix. No silent or empty track is generated.
- Replaced repeated file-level concatenation with one final `mkvmerge` write. First occurrences are normal inputs at absolute playlist offsets; later occurrences use chained `--append-to` mappings and per-track gap offsets. This retains leading and intermediate gaps without rewriting the growing final output for every logical track.
- Track-aligned fallback itself remains stream-copy-only and never performs audio conversion internally. Its completed Matroska output still enters the shared post-Remux audio stage, so selected conversion behaves the same after direct and fallback Remux. A standalone audio output with a sparse playlist timeline now fails visibly because a raw audio stream cannot preserve that gap without inserted samples.

### Sparse Audio Post-processing

- Propagated every fallback logical-audio interval into the shared final Remux and Encode audio path. FLAC, AAC, and Opus now process the actual continuous PCM intervals and rebuild leading or intermediate Matroska gaps without synthesized silence; the same interval layout is also part of silence and duplicate analysis.
- Kept one source-media read for normal batch extraction. A failed batch retries all intervals of one logical track together, and extraction, effective-depth detection, encoding, timeline rebuilding, or validation failure in any interval rolls back the complete logical track to its original stream.
- Changed duration validation from a whole-track comparison to interval windows that exclude authored gaps. Warning and fallback use the greatest positive shortening of any one interval rather than summing losses, keeping the threshold tied to maximum possible audible delay.
- Encoded sparse AAC and Opus intervals independently, normalized each to a single-track Matroska input, and rebuilt the logical track in one append operation. Sparse FLAC uses one FFmpeg encoder stream with explicit timestamp discontinuities because MKVToolNix rejects appending independently encoded FLAC streams. Sparse true-32-bit FLAC remains original rather than being down-packed through FFmpeg's 24-bit limit.

### Optional Physically Missing Non-video Occurrences

- Added the disabled-by-default Advanced preference **Allow partially missing non-video tracks** and captured it in both Remux and Encode requests. A BDMV-source Encode forwards the value to its staging Remux; Remux-source Encode does not need playlist recovery.
- With the option disabled, execution remains strict. With it enabled, only a selected audio or subtitle occurrence that the internal PAT/PMT parser confirms absent may continue to fallback. tsMuxer is still probed first; if it also cannot expose that PID, the occurrence is removed from that PlayItem's expected layout and recorded as a timeline gap. Missing video, format conflicts, parser uncertainty, and a tsMuxer demux or merge failure remain fatal.
- Final fallback concatenation requires every selected logical track to have at least one actual occurrence in the output window. The resulting audio interval map therefore contains the physical continuous runs and reaches the existing post-Remux FLAC/AAC/Opus and cleanup path without moving audio conversion into fallback.

### Removed Paths and Deliberate Boundary

- Removed the command-range PlayItem selection helper and the obsolete first-M2TS/reference-layout fallback assumptions. Single-M2TS SP keeps its source-local track-ID path because it is not an MPLS logical-track workflow.
- Kept compatibility checks within metadata exposed by MPLS and PAT/PMT. Payload-only changes such as PCM parameters or codec-private data cannot be proven by that metadata and are intentionally not pre-parsed or normalized. If MKVToolNix rejects such an append, the fallback fails and no partial part is promoted.

### Documentation and Verification

- Updated both README versions, the Blu-ray structure and media-format Wikis, developer guide, media-pipeline design document, code standards, i18n catalog, and focused audio/MPLS/M2TS/Remux/SP tests. The Wiki now distinguishes Blu-ray's per-PlayItem stream-selection model from Matroska's stable-track requirement and documents sparse audio conversion.
- Full-disc regression exposed and fixed three integration boundaries: Matroska language verification now compares normalized aliases such as `zho`, `chi`, and `zh`; duration fallback includes PCM lost while decoding the source interval instead of comparing only the already-short Wave64 file; and a multi-output FFmpeg extraction that mixes continuous and sparse tracks resets timestamps for continuous outputs, validates every Wave64 duration, and falls back per logical track when the batch result is unusable. Analysis failure after extraction likewise keeps that complete original track.
- The movie batch helper now loads the saved application configuration and forwards the same Remux audio settings and partial-missing preference as the GUI before calling the existing `episodes_remux()` workflow.
- Three requested UHD Blu-ray Remux regressions completed through that helper. *Avatar: The Way of Water* exercised a selected TrueHD occurrence physically absent from one M2TS with partial-missing enabled; both damaged/short TrueHD conversions exceeded the duration threshold and correctly retained their original tracks. Edited copies of the equal-duration *Avatar* playlists preserved leading and intermediate STN audio gaps; English TrueHD became FLAC, while the Chinese conversion's 1.480-second maximum interval loss retained the original TrueHD Atmos track. Edited copies of all four equal-duration *Zootopia 2* candidates preserved a 768.195-second DTS gap and a 163.121-second PGS gap; English TrueHD became 24-bit FLAC, the first explicit English language remained authoritative despite isolated STN language changes, and the lossy DTS track remained unchanged. After the continuous-track duration fix, a second complete *Zootopia 2* run from the restored playlists passed with a 6,464.833-second source timeline and a 6,464.814-second FLAC track, below the 0.1-second notice boundary.
- All test MPLS files were restored byte-for-byte from retained backups after validation. Remux products were retained under `C:\Backup`; all task-owned Wave64, aligned-part, tsMuxer metadata, and intermediate full-MKV files were cleaned after successful completion.
- All 261 repository tests, source compilation/import, split-interface synchronization, i18n auditing, diff checks, and CRLF verification passed. The focused offscreen dialog and real-tool sparse-timeline checks remain part of the automated coverage.

## Remux Gap Handoff and Cross-MPLS Physical Track Identity

Date: 2026-09-03

### Audio Timeline Handoff

- Remux now writes one adjacent `.audio-gaps.json` after audio-gap analysis. The file stores gap intervals rather than PCM runs and is bound to the exact output size and relevant track UIDs; continuous outputs keep a valid empty marker so later Encode work can distinguish them from sources that still require detection.
- Remux-source Encode validates and consumes that file before audio processing. If it is absent or invalid, the existing multi-output FFmpeg Wave64 extraction records packet timestamps with named `ashowinfo` filters. Detected discontinuities are materialized from the already decoded Wave64, so fallback discovery does not read the source MKV a second time.
- Fallback interval caches now follow every main-output rename into the final filename, drive post-Remux cleanup/conversion, and are written only after the final atomic mux. Failed task output cleanup also removes a sidecar owned by that output.

### Playlist-provider Aggregation

- Replaced cross-file PID and STN-slot comparisons with physical track signatures made from absolute `(M2TS path, PID)` relations. Persisted MPLS selections use source-qualified MPLS/bucket/slot keys, so equal PID or slot numbers from different playlists no longer collide by themselves.
- A complete-main MPLS match contributes only tracks whose physical relations do not overlap tracks already supplied by the main or an earlier provider. The combined **Edit Tracks** rows show their source MPLS and slot, are sorted by representative PID, and use the common default-selection algorithm once.
- A selected track exposed by a complete matching MPLS no longer forces track-aligned fallback merely because its GUI row belongs to that alternate provider. When the primary MPLS input identifies the PID and its referenced M2TS occurrences map consistently, the normal one-pass mux is used; fallback remains limited to layouts the primary input cannot express.
- A single-episode SP match applies the common default-selection algorithm independently to the main and SP MPLS. Runtime append deduplicates their physical signatures again, preserves original episode-track order, and appends accepted SP tracks in selection order. Obsolete helpers that reconstructed SP identity from one transport PID were removed.
- Interactive graphics remain visible as MPLS metadata but are disabled in **Edit Tracks**, because IGS has no Matroska subtitle-track representation. This prevents the normal subtitle fallback from treating authored menu state as an ordinary PGS track.

### Verification

- A real 41.625-second Avatar playlist with a final audio-free PlayItem produced a sidecar gap of `41.374667–41.624911`. Independent packet-timestamp detection found audio through `41.376`, a 1.33 ms frame-boundary difference. An additional edited 5.005-second playlist removed the middle PlayItem audio STN entries and produced `1.001–3.003` as the sidecar gap. Detection without the sidecar recovered the same two runs within 5.67 ms after fixing false splits caused by Matroska millisecond timestamp quantization. Both original MPLS files were restored byte-for-byte, and the Remux and comparison Wave64 products were retained under `C:\Backup`.
- Series Remuxes of Re:Zero season 3 Vol.1 through Vol.5 exercised both attachment modes with FLAC conversion disabled. Vol.1 aggregated the complete matching `00002.mpls` into one output with PCM PIDs 4352 and 4353. Vol.2 attached `00002.mpls` and `00003.mpls` only to episodes 1 and 2. The final Vol.3-Vol.5 run created 11 episodes and attached four alternate PCM tracks only to Vol.3 episode 2, Vol.4 episodes 1 and 3, and Vol.5 episode 2. All other episodes retained one PCM track; every requested attachment retained two. The run also exposed and fixed duplicate physical relations entering complete-match selection when two providers referenced the same video. All outputs completed audio cleanup without FLAC conversion, empty gap sidecars, or task temporary files, and the products were retained under `C:\Backup`.
- The repository suite contains 265 tests after adding focused IGS-selection, complete-match physical-deduplication, and MPLS-hidden direct-input cases; the complete suite and static checks pass.

## Focused Test Suite

Date: 2026-09-06

- Reduced the suite from 265 tests and 11,083 lines to 83 tests and 3,791 lines, removing checks of source strings, GUI details, and call forwarding, along with unused fixtures.
- Focused coverage on timing, track identity, audio gaps, and output safety. Consolidated repeated scenarios, strengthened assertions for subtitle timestamps and chapter tail trimming, and corrected cross-platform path fixtures. Updated testing standards and Wiki indexes.
- Verification: all 83 tests passed, and all 17 test modules imported independently.

## Source Audit Against Current Documentation

Date: 2026-09-06

- Removed unused GUI/Service helpers, obsolete subtitle/track/preview paths, and package re-exports that caused circular imports.
- Fixed duration calculation across 33-bit PCR/PTS wraparound. ASS/SSA duration now uses the maximum event end; UTF-16 retry is limited to UTF-8 decoding failures, and malformed subtitles fail explicitly.
- Shared subtitle discovery/parsing and track-language normalization to fix uppercase-extension and language-alias inconsistencies. MPLS caches now follow file size/mtime changes; removed the stale detail cache.
- Removed obsolete cleanup that could delete pre-existing files. Failed SP copies retain and report task-owned artifacts; collisions fail explicitly. Failed audio-gap metadata publication rolls media back to its temporary path.
- Fixed translation of error messages for opening files, playback, track locations, and VPy preview.
- Verification: all 88 tests and static checks passed. FFmpeg/MKVToolNix checks with generated media covered audio deduplication, gap sidecars, and decoded video-frame equality.

## Portable ISO Playlist Input for Subtitle Merging

Date: 2026-09-06

- Replaced Windows ISO mounting with shared 7-Zip playlist extraction for subtitle merging on Windows, Linux, and Docker.
- Moved discovery into a cancellable background task. Only MPLS files are extracted into private temporary storage, with cache reuse and cleanup on failure, cancellation, and window close.
- Merged subtitles use the ISO stem and are saved beside the image. ISO rows disable preview and are excluded from Remux/Encode.
- Linux setup now installs 7-Zip and checks for x64; Windows packaging includes 7-Zip and its license. Updated README, i18n, third-party notices, and the standards defining platform support by the setup scripts.
- Verification: all 89 tests, offscreen GUI checks, and UDF image extraction checks passed. Unprivileged extraction passed on Ubuntu 22.04 and Debian 12; subtitle merging passed in the repository Docker image.

## Documentation Scope and Maintenance Skill

Date: 2026-09-07

- Added a project documentation skill referenced by AGENTS and the code standards, guiding updates by readers, purpose, and actual behavior.
- Simplified the README, product constraints, and wiki; consolidated tool-build and audio-processing explanations and removed repetition and development-process narration.
- Verification: skill format and documentation link checks passed.

## Disc Selection and Reordering

Date: 2026-09-09 Commit: `feat(gui): reorder and select Blu-ray discs`

- Added source-row checkboxes and drag reordering. Model row moves retain nested playlist tables and edited commands; explicit header sorting replaces continuous sorting that conflicts with manual order and row population.
- Main-playlist selection, episode configuration, movie-mode subtitle merging, and SP generation now respect the chosen discs and visible source order. Movie rows and chapter-derived SP use the actual source-row number after earlier discs are excluded. Source reloads preserve the volume order and check states, and chapter buttons resolve the current disc row when opened.
- Output rows follow their playlist identities during selection/order changes so edited names and VPy controls stay with their sources. Reentrant checkbox changes request a final refresh from the latest visible state.
- Added bilingual operation hints and updated README and the interface guide. Added a focused regression for moved editor ownership and excluded playlist selection.
- Verification: 94 automated tests, i18n, mixin-contract, encoding, and whitespace checks passed. GUI checks with a multi-volume disc verified drag and header ordering, episode/SP exclusion, movie-mode disc identity and durations, edited filenames following their sources, and empty selection clearing outputs and preventing launch. Cross-platform GUI and media-output regression continue in the broader test campaign.

## Default Selection of Alternate Movie Cuts

Date: 2026-09-09 Commit: `feat(gui): select alternate movie cuts by default`

- Centralized initial playlist ranking with deterministic filename tie-breaking. Movie mode adds high-scoring cuts only when their durations differ materially and most of the shorter cut shares source video time with the primary playlist; repeated intervals are counted once. Same-length localized branches and alternate STNs retain a single default representative.
- Initial GUI command editors now contain one command per selected main MPLS in visible playlist order. Movie outputs receive a per-disc sequence suffix when multiple main playlists are selected, fixing duplicate automatic filenames within one disc.
- Updated both README and disc-structure wiki versions and added a focused decision regression for alternate cuts, duplicate STNs, localized branches, and unrelated bonus content.
- Verification: 9 targeted tests, Python compilation, i18n, mixin-contract, encoding, and whitespace checks passed. GUI regression selected two cuts with distinct names and matching durations for a dual-cut disc, while a same-duration branching disc kept one main output. Media execution and cross-platform regression remain part of the broader test campaign.

## getnative Sample Agreement and Uniform Frames

Date: 2026-09-09 Commit: `fix(getnative): retain all sample agreement and skip blank frames`

- Removed the three-sample cap from height-group ranking. Every usable sample now contributes its bounded weight, preventing a larger group of consistent curves from losing its additional support against isolated higher-resolution estimates.
- Skip spatially uniform RGB samples before kernel analysis, using the metric's five-pixel border exclusion. This prevents numerical noise on blank frames from producing valid-looking native-resolution estimates and avoids unnecessary kernel work.
- Added a bilingual skip message, updated the encoding wiki, and extended critical regressions for group agreement and uniform-frame rejection.
- Verification: seven focused tests and static checks passed. Replaying captured real-media results selected the supported height for both representative episodes, and their captured uniform frame was rejected before analysis. Fresh GUI and cross-platform regression continue in the broader test campaign.

## Cross-platform Regression and Fixes

Date: 2026-09-10 Commit range: `1c7eee0..9afd36d`

- Completed representative GUI and real-media regressions for disc selection and ordering, alternate movie cuts, Remux/Encode, subtitles, chapters, and Windows/Docker. Fixed row-mapping errors during source changes and subtitle imports, standalone audio selection, implicit color conversion in FrameCheck, and misleading mux progress messages.
- Reproduction details, fix commits, media validation, and the remaining MyGO channel-layout, Vulkan-environment, and mixed-HDR source limitations are documented in the [September 9–10 cross-platform regression record (Simplified Chinese)](../testing/2026-09-09-regression.zh-Hans.md).

## Shared Python Runtime for VapourSynth and getnative

Date: 2026-10-27

- Merged getnative's native graphs and curve collection into its Python module. Sample workers call VapourSynth directly and share the ranking calculations; progress reporting and the memory benchmark follow the same worker path.
- Windows setup builds VapourSynth Classic and its required core plugins for the selected system CPython, installs the matching binding, and records Python ABI and dependency revisions for upgrade checks. The build adapts Cython enum exports and VSScript's Python loader to the selected interpreter.
- Windows packaging shares the application support directory with VSScript, includes a standard-library archive, and collects one NumPy package for both importers. Updated runtime paths, dependency license collection, and bilingual documentation.
- Verification: 96 automated tests and static checks passed. Python 3.14 and 3.15 bindings produced identical 16-kernel reference curves. Windows source and frozen GUI getnative/Encode checks completed with matching video presentation timestamps, unchanged decoded audio, and no decoding errors.

## Linux VapourSynth Plugin Upgrade Tracking

Date: 2026-10-28

- Linux setup inspects each requested plugin file in a dedicated namespace and prefers its exported or registered version. Releases that cannot be identified completely use `plugins/version/version.txt`, with records tied to the installed file's SHA-256.
- Version comparisons control upgrades for managed plugins, including the compatible L-SMASH-Works revision and descale capability check. Fallback versions are recorded only after successful installation and loading.
- Plugin archives and source trees use a temporary build directory. L-SMASH-Works dependency checks finish before replacing an existing plugin.

## Repository-managed VapourSynth Python Filters

Date: 2026-10-28

- Added the 11 Python filter scripts with per-file provenance, upstream attribution, available license texts, and explicit records of missing license declarations.
- Windows and Linux setup synchronize script and notice contents through one installer, so existing files are updated when the repository snapshot changes. Linux and Docker install scripts from the repository instead of extracting the portable tools archive.
- Windows packaging collects the repository scripts and their notices directly, with its module search path selecting the same snapshot. Third-party notices distinguish Python scripts from the native plugin bundle.
- Verification: synchronization and repair passed on Windows PowerShell 5.1 and Ubuntu 22.04/26.04. Existing and repository copies produced identical 16-kernel getnative curves; the Windows package loaded the shared scripts and NumPy through its bundled VSPipe. Docker's copied source layout and preloaded imports were checked without building an image.

## Independent Windows VapourSynth Components

Date: 2026-10-28

- Replaced the portable tools archive with per-component upstream releases and source builds, using the Linux setup repositories and VS Classic compatibility limits. Windows source builds use MSYS2 UCRT64, the installed Classic SDK, and parallel build jobs; DFTTest receives a combined-thread FFTW library, and SangNomMod exports the `SangNom` name used by the Python filters.
- Added `vapoursynth-components.json` to record installed plugins, dependencies, source revisions, and file hashes. Windows and Linux share native version detection and hash-bound `version/version.txt` fallback records; setup retains versions meeting the requirement and updates missing, unreadable, or older plugins. Shared dependency DLLs live beside the core runtime, outside the plugin scan directories.
- Installed VSEdit under its own `vsedit` directory. Launches clear inherited Qt search paths and select the matching VSScript library and shared DLL directory. Packaging adds the editor after main dependency analysis to preserve its private Qt distribution without duplicate root Qt libraries, omits unused Tcl/Tk, and generates portable editor paths.
- Statically linked vs-placebo dependencies and source-built compiler runtimes, stripped source-built plugin symbols, and shared the DFTTest FFTW library with MVTools. Build profiles refresh previously managed source builds when link options change; the dependency manifest retains only libraries still in use.
- Reworked bilingual third-party notices around individual component sources and collected upstream license texts, dependency notices, and editor Qt source information. Python filter attribution retains the original archive provenance.
- Verification: native plugin imports, repeated version checks, fallback hash invalidation, and release ordering passed independently of media processing. Windows bundle checks confirmed private editor Qt libraries, absent Tcl/Tk, and importable plugins with their packaged dependencies. Shared version detection and Debian version ordering checks passed on Ubuntu 22.04 and 26.04.

## Windows Builds and Automated Publishing

2026-11-09

Windows setup adds `-Mode Build`, caches compiled artifacts, and builds x265 and SVT-AV1 with Ninja. Desktop setup reuses eligible Visual Studio Enterprise 2026 installations. GitHub Actions publishes the Windows x64 package and its build record over SFTP on pushes to `main`, then attaches the package matching the tag's commit when a Release is published. The app shows the build's commit hash and time and checks Release versions and server package commits separately.

## Source-built Windows Qt Tools

Date: 2026-11-11

- Windows setup replaces the upstream MKVToolNix installer and prebuilt VSEdit archive with managed source builds. It installs MKVToolNix under the configured `mkvtoolnix` directory and keeps VSEdit in `vsedit`. Both installs include their private runtime files and use separate verified caches. VSEdit uses the MSVC SDK matching PyQt6's Qt version. MKVToolNix uses MinGW UCRT64 and a separately cached static QtCore without ICU. The four commands share `libmtxcommon.dll`, which links QtCore and exports the symbols the command-line objects reference.
- Windows packaging generates launchers, shares PyQt6's Qt DLLs and plugins with VSEdit, and reuses compatible MKVToolNix dependencies already in the package. Updated the bilingual path rule, third-party notices, and the VSEdit cache message.
- The Windows publishing workflow extracts the archive and checks the runtime layout, tool entry points, and a FLAC and SRT mux before upload.
- Verification passed for 101 unit tests, both source builds, both cache restorations, and a fresh archive extraction. VSEdit launched and previewed a frame using the bundled PyQt6 Qt and VSScript.
- The static QtCore build passed source compilation, cache restoration, and upgrade of a managed installation. Package checks covered the extracted archive and MPEG-2 transport, Opus, FLAC, and SRT muxing and extraction.

## Smaller Windows Packages

Date: 2026-11-11

- Windows setup builds L-SMASH Works with the AviSynth and VapourSynth entry points and the FFmpeg decoding libraries. L-SMASH Works shares Shaderc with vs-placebo, and ASSRender shares libass with the application. The source-built Bilateral links its compiler runtime statically. The smaller shared FFTW DLL retains SSE2, AVX, and AVX2.
- Setup strips tsMuxeR, fdkaac, x264, and libass when installing them. Packaging uses a smaller libsndfile for Wave64 PCM analysis, compacts the pycountry JSON databases, and applies the stronger 7-Zip settings. The bilingual third-party notices record the new link layout and the libsndfile source and license.
- Setup selects installation and upgrades through the existing version and cache rules. To regenerate a tool at the same version, remove its installed output and any cache that would restore it before running setup.
- Verification covered 101 unit tests, extraction and launcher checks, matching H.264, HEVC, VP9, AV1, and MPEG-2 frames, H.264 and HEVC Vulkan decoding, FFTW filters, ASS rendering, and Wave64 bit-depth detection in the frozen worker. The test package measured 283.15 MiB extracted and 68.45 MiB archived. The VapourSynth plugins and their dedicated dependencies measured 53.82 MiB.

## Desktop Launch, Logging, and Updates

2026-11-12

- Desktop launches are detached by default, with tray support and window restoration on relaunch from the same directory. The log viewer captures tool output and can save it under `logs/`. Changing the Remux source on the Encode page refreshes the main and SP rows.
- Settings adds font and background controls. Tools groups update checks and launch shortcuts. The Windows package installs verified updates with rollback. Icons are stored in `resource/` and the updater in `tools/`. Updated the bilingual interface guide.
- 101 unit tests and Windows launch, logging, and update rollback checks passed. Linux desktop launches and online updates from a published bundle remain to be verified.

## Windows ARM64 Source Environment

2026-11-14

Windows setup uses native installers and CPython on Windows 11 ARM64, with a separate ARM64 build cache. It builds the default VapourSynth R79 runtime and plugins with CLANGARM64 and builds VSEdit with MSVC and ARM64 Qt. R79 uses NEON and detects I8MM and FP16 FHM at runtime. Selecting Classic uses a private x64 Python with x64 plugins and VSEdit. Generated VPy scripts use SmoothGrad for CPU debanding when vs-placebo is unavailable. VSPipe frame output and VSEdit preview passed checks on Windows 11 ARM64.

## VapourSynth R79 and Classic Compatibility

2026-11-14

- Encode and FrameCheck use the VSPipe container options shared by Classic and R79. Metadata probing resolves relative paths from the original script directory, reads output 0, and normalizes color range.
- The Windows x64 package keeps the upstream R79 wheel layout with shared bundled CPython. System VSPipe starts with system DLL lookup and can use an independent VapourSynth installation.
- Windows x64, Linux and the container use R79. Linux setup uses an application Python 3.12 environment where system Python is older, and the Windows installer builds a descale DLL for R79 with integer input and blur support.
- Real-media checks for both runtimes covered 10-bit x265 output and FrameCheck. Windows runtime smoke checks passed under Wine.

## Windows ARM64 Packages and Publishing

2026-11-14

- Both Windows architectures use the same Build-mode workflow and PyInstaller recipe. GitHub Actions uploads the archives and SHA-256 build records to the project's server directory and attaches both verified packages to the Release for the matching commit. The application updater selects its architecture's package and uses the new download path.
- The ARM64 package uses native MSVC launchers and shares PyQt6's Qt DLLs with VSEdit. Both architectures share libass, FFTW, and the Shaderc and Vulkan DLLs with the VapourSynth plugins. Build mode includes the Vulkan-enabled plugins and caches the locally built ARM64 R79 wheel, SDK, and runtime. ARM64 SVT-AV1 enables LTO, and vs-placebo uses the same static dependencies as x64.
- The archive verifier checks binary architecture and shared runtimes and exercises VSPipe and the Matroska tools. Component smoke checks passed on Windows 11 ARM64.

## Ubuntu 26.04 PyInstaller Package

2026-11-15

- The x64 package uses one CPython shared library, one NumPy installation, and one VapourSynth R79 wheel for the application and the embedded scripting tools. VSEdit and MKVToolNix use the same Ubuntu Qt libraries as PyQt6. The package stores Python's standard library in a ZIP archive and selects Qt plugins before collecting their dependencies.
- Packaging keeps the installed media tools, VapourSynth filters, and model files. It strips unused symbols, compacts the ISO language databases, and creates a tar.xz archive that preserves executable permissions and symlinks.
- On Ubuntu 26.04.1, a fresh extraction launched through XCB and passed VSPipe subtitle rendering, x265 10-bit output, FLAC/AAC/Opus encoding, Matroska muxing and extraction, mpv playback, and VSEdit startup checks. The archive measured 171.7 MiB.

## Ubuntu Package Publishing and Linux Setup Cache

2026-11-15

- Removed the project Docker image and container-specific application paths. The wiki explains how to run the Ubuntu executable in a container using mounted package, media, and configuration directories.
- The Ubuntu 26.04 x64 workflow builds and verifies the package. Windows x64 and Ubuntu use the same SFTP publisher and server directory. The Release workflow selects the matching commit and verifies SHA-256 before attaching each archive.
- Linux setup reuses upstream downloads, APT packages, Python wheels, and compiler outputs. Package builds also restore installed native tools, libraries, and filters when their installation paths and APT dependencies match. Setup still runs the tool version and feature checks.

## Tool Paths in `config.json`

2026-11-16

- Store tool, library, and plugin paths in `config.json`. Import recognized assignments from a frozen installation's old settings file as data. MKVToolNix uses one directory, migrated from the old `mkvmerge` path when available. The settings table shows resolved paths, including libass and mpv, and each worker captures the paths at launch.
- Desktop setup displays initial paths, waits for confirmation, and rereads the file before using the installation paths. Windows Desktop setup writes the normalized VSEdit and MKVToolNix paths back to `config.json`. Linux VSPipe receives the configured plugin directory with both packaged and external executables.
- Linux playback and Desktop setup use the configured mpv directory. The Ubuntu package defaults to its own `_internal/mpv/` directory and preserves it during updates.
- Verified the Linux setup confirmation and reread and mpv playback with a relative configuration directory. With a simulated frozen layout and real Linux tools, Encode and FrameCheck completed a six-frame HEVC 10-bit MKV using a relative MKVToolNix path and an external VapourSynth plugin directory.

## Ubuntu 26.04 ARM64 packaging and releases

2026-11-16

- Added a native ARM64 build and PyInstaller spec. Both Ubuntu architectures share packaging, server publishing, and Release workflows. The updater selects the archive for the running architecture.
- Linux Build mode restores installed components and APT dependencies by architecture. Ubuntu package verification checks native binaries, Vulkan support in mpv and FFmpeg, and the bundled VapourSynth filters.

## VapourSynth Plugin Release Selection

2026-11-16

- Windows and Linux use a shared upstream release list to select stable VapourSynth plugin versions. Setup checks the selected version before reusing installed plugins or build caches and records source tags when the plugin reports an older or incomplete version.
- Release selection accounts for Classic and older Linux FFmpeg libraries. Ubuntu x64 packages build zsmooth for the baseline CPU, and Windows ARM64 builds zsmooth with the Zig version specified by its upstream source.

## Ubuntu and Windows Build Caches

2026-11-16 to 2026-11-17

Ubuntu and Windows builds validate each component cache against upstream versions, build options, and relevant dependencies. Compatible archives migrate after verification. Windows tracks the linked FDK-AAC library version separately when building `fdkaac`. The workflows save snapshots when their contents change and keep the two most recent snapshots per architecture and cache group after a successful restore and package verification. Ubuntu caches the APT manifest alongside its `.deb` files.

## Source Runtime Portability

2026-11-17

- Source runs discover tools through PATH when the configured path is empty. Setup fills installation destinations, and MKVToolNix tools resolve together.
- Use Qt for opening files and directories. Desktop shortcuts, appearance settings, and package updates use the integrations available on the host.
- Source workers start with spawn. getnative uses available memory to set its worker limit and processes one sample at a time when the memory probe is unavailable.
- Verified both dialog titles with the same Blu-ray playlist. Source GUI startup and tool discovery passed on Ubuntu and Windows.

## Linux folder packages and updates

2026-11-20

The publishing workflows produce a Linux folder package for each architecture with Python, a private glibc and its matching ELF dynamic loader. The launcher starts the application and dynamically linked media tools through that loader with the bundled shared-library directories on its search path. This lets the same archive run on Alpine with musl and on NixOS with its own library layout, without installing runtime libraries through APT.

The build checks the ELF ABI notes to ensure that private glibc and Qt 6.6 target Linux 3.17 or earlier. It records the highest kernel requirement among the current Qt libraries and their dependencies. Before PyQt loads, the launcher selects the current Qt on eligible kernels and the bundled Qt 6.6 on older ones. VSEdit always uses the Qt 6.6 runtime it was built against. On kernels without `pidfd_open`, the updater waits for EOF on a pipe to detect when the application exits. Both architectures were verified on Linux 3.17.

## Linux source setup and build caches

2026-11-20

Setup checks the dependencies for full-feature tool builds. Build caches the uv CPython distribution, Qt 6.6 SDK and installed components, including the RIFE plugin and models. A verified cache can be used without installing APT packages.

## Windows x64 compatibility package

2026-11-21

The dedicated Actions workflow builds a Windows 7 SP1 x64 package with PythonVista and CrystalIDE's Qt backport through the shared Windows package spec. It rebuilds MKVToolNix, VSEdit, VapourSynth R79, the Rust HDR tools and baseline x86-64 zsmooth. R79 resolves the MSVC filesystem library's `CreateFile2` import through a `CreateFileW` adapter. The package omits vs-placebo and MKVToolNix's DVD IFO chapter reader because their dependencies import newer Windows APIs.

The standard x64 package passed the shared verification after rebuilding. The compatibility archive passed on the build host and on Windows 7 SP1 with the required updates. The guest verified VSEdit and both HDR CLIs, generated two VapourSynth frames with zsmooth, and muxed, inspected, edited and extracted a synthetic FLAC and SRT Matroska sample. The main window was created and responded to a Win32 message in the noninteractive guest session.

## Native macOS packages

2026-11-22

Added native Intel and Apple silicon packages targeting macOS 11 and later. Both include the current Qt release and Qt 6.6. The GUI and VapourSynth R79 share a Python runtime and use the standard Windows R79 plugin list. Linux and macOS share a script that adapts L-SMASH Works source code to the FFmpeg 9 API. Each Mac runner caches compiled components individually, verifies its ZIP and uploads it with a checksum and commit record. The Release workflow attaches all seven platform packages.

The macOS application supports Finder desktop shortcuts, reopening from the Dock, and video and Blu-ray playlist previews in IINA with external subtitles. The updater verifies the archive and application signature before replacing the bundle and restores the previous version if the new GUI fails to start. Settings, update controls and the notices page follow the Linux layout, with separate notices for each platform.

On macOS and Linux, light mode picks up the desktop accent, titles follow the selected font size, and the log window can be minimized independently. Background FFmpeg jobs retain their output colors in the log. On POSIX, cancelling an encode terminates its process group.

Intel tests on Big Sur and Tahoe covered GUI startup, filtering, encoding and remuxing. The Big Sur VM used an Ivy Bridge CPU model. Tahoe tests also covered IINA playback from a Blu-ray source and update rollback. Desktop accent colors and log windows were checked on GNOME, Xfce, MATE and LXQt.

## FreeBSD amd64 package

2026-11-24 · Based on `f420de5`

Added native desktop setup and a relocatable amd64 archive with a private runtime, one Qt installation, mpv with Blu-ray and VapourSynth support, and the R79 filter set. At startup the application resolves bundled tools and uses the existing Unix desktop integrations. The archive ships the build system's C++ runtime and the FreeBSD 14 libraries whose SONAMEs changed in 15. The release workflow builds on 14.5, stores the runtime and build inputs in one cache, and attaches the archive and checksum to releases.

FreeBSD X11 title bars follow the application or log theme when the window manager supports system move and resize. The settings dialog follows the Linux button order, and bundled Qt translations localize file dialogs. The separate English and Simplified Chinese license notices use the Linux and macOS per-component format.

On FreeBSD 14.5, GUI checks against Linux used 150% Qt scaling, and media checks scanned two Blu-ray discs and played SDR H.264 and UHD HEVC samples. The same archive ran on FreeBSD 15.1 with a Haswell CPU model, where tests covered GUI startup, the bundled media tools, and VapourSynth filters. MVTools failed to load on the tested x86-64-v2 model, so the archive requires x86-64-v3.

## Native Wayland title bars and FreeBSD package verification

2026-11-24

Linux and FreeBSD share application-drawn title bars under native Wayland. Each title bar updates in place with the application theme or the log window's separate theme. The compositor handles move and resize. The launcher prefers XWayland when available.

The FreeBSD cache retains libplacebo and RIFE checkouts, the Cargo index, and the Go build cache. A failed check of the current week's runtime cache triggers reconstruction from cached components. Package checks render frames with bundled CPU filters and exercise 7-Zip and tsMuxeR on generated media.

KDE on Linux and a nested Qt Wayland compositor on FreeBSD 14.5 passed theme and window-control checks. FreeBSD Xfce and Linux KDE supplied the light-mode accent color. Tests of the same archive on 14.5 and 15.1 covered VSEdit preview, mpv with uosc, Dolby Vision and HDR10+ extraction, and software Vulkan rendering with libplacebo and RIFE.

## Per-device video encoding

2026-11-24 to 2026-11-25 · Based on `c315233`

For Blu-ray and Remux sources, each main or SP video can be assigned to an enabled CPU or GPU. Each device processes its rows in order, and different devices can encode concurrently with separate VPy scripts. GPU encoding is opt-in.
The capability tool queries the driver before FFmpeg verifies formats, bit depths, and built-in presets with short encodes. Settings can run the same checks and copy the diagnostic report. Windows Quick Sync uses the selected D3D11 adapter with system-memory frames.
Vulkan selects adapters by UUID and groups 8-, 10-, and 12-bit 4:2:0 FFV1 with the same GPU's vendor encoders. Windows, Linux, and macOS builds enable `ffv1_vulkan`. VideoToolbox adds ProRes 422 and 4444. On Windows ARM64, GPU encoding uses NVIDIA adapters.
Settings gives CPU and GPU a copyable parameter preview and a custom preset editor. GPU presets are saved by device, codec, and bit depth.
Hardware HEVC retains compatible static HDR and uses verified post-encode injection for Dolby Vision and HDR10+. Encode continues and reports omitted metadata by row. Final MKV muxing preserves source timestamps.
On Windows with an RTX 5070, tests covered CPU and NVENC in one batch, 8- and 10-bit H.264, HEVC, and AV1, and 10-bit NVENC HEVC retaining all three HDR metadata types.
x265 and NVENC encoded the tested Profile 7 samples as Profile 8 with matching timestamps. Vulkan FFV1 preserved decoded pixels and timestamps at all three depths. Software-generated ProRes samples preserved timestamps through MKVToolNix.
The Windows ARM64 query tool cross-compiled, and offscreen Qt checks covered both source modes and preset persistence. Native ARM64, Quick Sync, AMF, and VideoToolbox runtime checks remain pending.

## Editable CPU encoder commands

2026-11-25 · Based on `a713585`

CPU Encode uses a shared command builder for the visible defaults and captures the editable command when the task starts. The output placeholder lets aomenc, rav1e, and compatible encoders share the Y4M and timestamp-based muxing workflow. Built-in commands use a separate placeholder for automatic metadata options.
Windows tests encoded a short VFR source with x264, x265, SVT-AV1, aomenc, rav1e, and NVENC, verifying the output formats, frame counts, and timestamps.
An offscreen Remux-source task launched rav1e from the visible command and completed after the command field was edited again.

## Chroma sampling for CPU and GPU Encode

2026-11-25 · Based on `a713585`

Per-device settings capture chroma sampling with bit depth. A managed VPy conversion applies the row's output format, and x264 generates matching profile and color-space options.
GPU discovery lists driver capabilities. Short encodes of the current selection populate the chroma dropdown after FFprobe verifies the actual output. ProRes sampling follows its preset.
Windows checks covered the dynamic selector, x264 and x265 4:2:2 and 4:4:4, and RTX 5070 NVENC and Vulkan trials. A mixed-device Remux-source task produced verified 10-bit x264 4:4:4 and NVENC HEVC 4:2:2 MKVs.

## Output resolution for Encode

2026-11-25 · Based on `e76d350`

The Encode request captures a batch resolution and optional row overrides. Preview and Encode share the VPy sizing step. Managed hardsubs render on the resized picture, and the encoder output is checked against the planned dimensions. Dolby Vision L5 offsets account for crop and scale, and HDR10+ retention checks processing windows.
Windows tests covered Blu-ray and Remux input, mixed CPU and GPU rows, verified VFR timestamps, and NVENC reinjection of HDR10+ and Dolby Vision after resizing.

## Batch HDR to SDR

2026-11-25 · Based on `948e8cc`

A default-off Encode setting applies the same BT.709 tone mapping in preview and encoding. Dolby Vision on UHD Blu-ray uses the Profile 7 base layer. Remux input with Profile 5 uses the decoder's RPU to reconstruct colors. The SDR path verifies color signaling before muxing.
Windows x264, x265, and NVENC checks covered HDR10, HDR10+, HLG, and Dolby Vision profiles 5, 7, 8.1, and 8.4, including FEL RPU and VFR timestamps. The default HDR path was checked with a source carrying both Dolby Vision and HDR10+.

## Blu-ray table loading responsiveness

2026-11-27 · Based on `bb44a6a`

The disc scanner retains the first PTS and duration of each referenced M2TS stream alongside the parsed chapters. The main output table reuses those readings for chapter-bounded ranges and derives the displayed clip names from the same range calculation. Episode rows, derived timing and remux commands use the existing cancellable GUI update queue before the SP scan starts.

Four-volume Remux checks in WSL compared the contents of 24 main rows and 64 SP rows with the previous output and exercised cancellation and source replacement during table updates. The timing and scan regression tests passed.

## Large ASS files and binary SUP processing

2026-11-27 · Based on `00371eb`

ASS and SSA scan workers return durations calculated from event timestamps. The optional CPython extension handles timing scans, event parsing, timestamp shifts, and batched serialization. The merge worker builds complete ASS models, copies event fields while sharing immutable values, and writes both destination copies from one serialization pass. The Python parser handles other timestamp spellings and source runs without the extension. Package builders compile and verify the extension with the target interpreter. SUP uses `struct` to read PGS headers and retains the compressed image data when shifting or cutting blocks. During append, it combines the two latest distinct timestamps from the retained and incoming blocks to apply the outlier rule without rescanning merged data. Windows and Ubuntu-26.04 WSL checks used 22 ASS files totaling 1.59 GiB, playlist-only Blu-ray folders, and two Blu-ray PGS tracks. The 23 subtitle rows and 18 ASS outputs matched the baseline after newline normalization for the output files, and the merged and cut SUP outputs matched byte for byte. Focused tests covered UTF-16, reordered ASS fields, cancellation cleanup, and wrapped PGS timestamps.

## Native ASS-to-SUP image processing

2026-11-27 · Based on `00371eb`

The ASS-to-SUP converter composites and crops the libass mask chain, computes PGS palette opacity, and encodes scanline runs in the shared C extension. The default path passes encoded graphics from the render workers to the SUP writer. The BDN XML and PNG export remains available through `--keep-temp`. Each worker samples the first frame of its assigned range to preserve an active subtitle across range boundaries.

Windows and Ubuntu-26.04 WSL checks converted the complete first episode of Shigatsu wa Kimi no Uso and compared the SUP bytes against the original image and packet algorithms with the same first-frame rule. Both platforms also exercised Blu-ray-compatible output with and without retained intermediate files.

## Shared getnative coarse filters

2026-11-27 · Based on `00371eb`

Getnative workers group compatible samples and splice their luma clips for the coarse scan. Each kernel and candidate height uses one filter graph per group. The worker reads a separate error curve for each frame and uses it for that frame's fine scan and winning-kernel verification. Small groups and bounded frame requests limit the live graphs. A shared-graph failure triggers individual sample analysis.

A Windows 1080p Blu-ray run took 450.5 seconds before the change and 357.9 seconds with grouping. All 20 sample records, the 288 kernel records, and the final resolution, kernel, and confidence agreed. Ubuntu-26.04 WSL checks compared the coarse and fine errors and the verification result for two original-disc frames with both shared and individual graphs.

## Per-video encoder parameters and the local Encode MCP assistant

2026-11-27 · Based on `24679c8`

Encode snapshots carry a per-row parameter override keyed by source, device, and codec. CPU command capture keeps the parameter span so overrides can replace that span while preserving the executable and the surrounding template. GPU rows keep their selected device, codec, depth, and chroma format.

A stdio MCP bridge connects to the active Qt window through an authenticated local socket. Project sessions can save requirements, inspect the selected MPLS and chapter ranges, and report encoder recommendations from the app's capabilities. Video sessions stage a script and encoder parameters for one row. VapourSynth comparison jobs render aligned frame pairs in a worker and save the images and observations with the proposal. The Encode controls are updated after applying a current, compared proposal.

The main window and the Encode assistant share a documentation viewer backed by the bundled README pages and `docs/` tree. It resolves relative page and heading links and keeps the browsing position in history. The MCP bridge uses the same documentation index when a client requests a page.

The project assistant manages optional requirements profiles in the GUI. The Codex entry opens an interactive terminal with MCP settings for the active assistant. A Windows check exercised the profile controls and used the launched MCP configuration to sample a synthetic frame and display a report with no selected profile.

The stdio bridge announces the client's MCP name and version through a separate local socket, which the assistant uses to track live connections. Configuration export checks the bridge interpreter before copying its command. A Windows check used two stdio clients to verify presence, disconnection, and reconnection after reopening the assistant. The copied configuration also returned an image from a synthetic clip.

Windows checks used two main MKVs and one independent SP to exercise both MCP scopes, comparison images, and real x265 outputs with different row parameters. The playlist and episode inspection used the first volume of Run with the Wind. Ubuntu-26.04 WSL also exercised the project session, image returns, and applying a proposal.

## AI client connections and conversations in the Encode assistant

2026-11-28 · Based on `24679c8`

The assistant lists live MCP connections and uses the reported client identity to select Codex App Server, ACP, or the Claude Code CLI. Windows discovery also recognizes the Copilot and Cursor CLI launchers. Conversation IDs and messages are saved per source, workflow, video scope, and client. A verified ID can link a conversation started in the client. The opening message directs the model to read the requirements through MCP. Assistant-initiated turns can use the Encode tools for that session, and the review pane appears for proposals, reports, and comparisons. The composer handles Ctrl+Enter from the main keyboard and keypad. Windows checks opened ACP sessions in OpenCode and DeepSeek Harness, reloaded OpenCode and Cursor sessions, and read an existing ChatGPT desktop conversation through Codex App Server. A Qt check read the selected profile through MCP and used a simulated client to start, continue, and link conversations. OpenCode appeared in the selector on connection and was removed on disconnection. A Codex session on the first volume of Run with the Wind read the selected profile and documentation, checked the playlist and episode ranges, saved a profile and selected it in Qt, and compared two frames each from EP2 and an independent SP. Applying the proposal changed the test control from 0.5 to 0.35, and a later turn read back the value in the same conversation. Cursor also read the profile.

## VPy templates and per-video Encode scripts

2026-11-28 · Based on `24679c8`

The bundled VPy is a read-only template asset. Settings manages the default and user templates and imports older saved defaults. Loading media creates a working VPy for each video. Blu-ray rows bind to the path shared with the Remux stage planner. Remux-source rows bind to the existing MKV. A row's script stays editable while its source path follows output naming changes. The Encode request captures the edited script, and each worker prepares the selected output format on its own copy.

The MCP bridge lists and reads templates, adds new ones, and can save a row's script as a reusable template. Script proposals apply to the designated row after comparison and review.

On Windows, loading the first volume of Run with the Wind produced eight independent scripts. The real Remux planner agreed with the scripts' input paths for the main videos and independent SPs, and a VapourSynth comparison and assistant proposal verified editing one row. A short Remux-source x265 encode produced the 256 × 144 10-bit output requested by the edited script captured before the job.

## Packaging cache size and reuse

2026-11-29 · Based on `ef50458`

Each package job uses the current combined snapshot as its restore path. Linux keeps the assembled uosc bundle and APT archives referenced by the runtime manifest, and drops source downloads after building. FFmpeg takes its AMF headers and license from a sparse checkout. FreeBSD drops Ports downloads after packaging. The Windows compatibility snapshot keeps the compiled zsmooth plugin and drops its Zig compiler download. On macOS, uv prunes downloaded wheels, and changes to native components and Conda packages advance the cache key.

Windows and Ubuntu-26.04 WSL checks exercised snapshot compaction, archive reuse, and stable keys for unchanged build data. A sparse AMF checkout matched the headers and license from the full upstream archive byte for byte.

## Blu-ray output ranges and generated mux commands

2026-12-12 · Based on `630b9f9`

Main jobs now derive MKVToolNix arguments from the track selection and per-output intervals. A 90 kHz playlist timeline carries the same cuts from the main table to direct and track-aligned muxing and to chapter rebasing. Automatic trimming examines both episode edges, including partial PlayItems, after chapter grouping. The time editor previews adjacent frames and reads CLPI entry points and indexed AVC or HEVC picture headers on demand.

On Windows, the first volumes of *The Morose Mononokean* and *The Ice Guy and His Cool Female Colleague* exercised 1.001-second cuts at opposite ends. Six short MKVs were compared with decoded source frames. The five IDR tests retained the expected frame counts. An open-GOP non-IDR end dropped two frames. A cut starting on the next PlayItem used the track-aligned path to avoid carrying the skipped prefix into the first timestamps.

## Shared tsMuxer extraction for Blu-ray Remux and Encode

2026-12-12 · Based on `8e6bf5b`

A common track plan replaces MKVToolNix playlist preflight, direct and per-clip disc mux paths, and post-split SP appends. tsMuxer 4.0 uses `--json` reports and STN slots for full or shortened playlists. PID changes and extraction retries affect individual tracks. The optional partial-missing policy permits non-video gaps after isolated retries fail.

Disc audio cleanup and conversion precede the final mux and reuse continuous-run validation. Disc Encode removes the staging MKV. The default VPy reads elementary video with BestSource. Dual-layer Dolby Vision encoding uses BL and injects RPU from EL afterwards. Setup includes BestSource R21 for VapourSynth R79 and Classic. The pipeline documentation, selection and failure rules, UI messages and translations were updated together.

Automated checks cover ranges, changing PIDs, missing tracks, SP attachment and output safety. All 408 decoded frames in a cross-clip chapter sample matched the disc. A dual-layer UHD sample verified Profile 7 and TrueHD Atmos retention during Remux and Profile 8 after BL encoding and RPU injection. Segmented samples exercised audio gaps and native TextST timing. Elementary input was tested on Windows and Ubuntu under WSL. Full cross-platform packages still need regression testing. Intra-clip damage repair remains outside this pipeline.

Five real-disc regressions covered feature-length UHD titles, alternate playlists, episodes, attached audio and menus. Matching physical windows share a demux pass. Crop sampling seeks on the original disc clock. The changes correct displaced clocks on whole-clip extras and prevent duplicate DTS frame removal at joins. TrueHD uses `A_MLP` to avoid leftover AC-3 frames after resynchronization. Audio analysis and decoding share a pass. FLAC encoding is skipped if the decoded audio already exceeds the duration loss limit. Avatar: The Way of Water completed extraction in one pass after an earlier buffer overflow. The Zootopia 2 trial matched 718 video frames to 718 RPUs. Three series were checked with bitstream and decoded audio hashes. The Yuzuki trial covered all selectable extras, including a clip shorter than 360 frames.

Follow-up checks covered renamed chapter extras, CLPI language tags on standalone M2TS files, and two STN slots exchanging PIDs across PlayItems that reuse a clip. The 480 video frames and both audio tracks in the temporary playlist each spanned 20.020 seconds. Decoded audio hashes matched both reference sequences. All three Opus intervals started within 0.5 ms of their intended times.

## Function tabs and startup preferences

2026-12-15 · Based on `790e4a2`

Removed the unfinished Blu-ray DIY page, its track conversion and subtitle controls, and the corresponding translations and documentation. The main window and startup settings now share one page list. Tabs carry their function IDs so their positions can change without redirecting an action. Configurations that selected the retired page open Blu-ray Remux by default and retain the other preferences.

Offscreen Qt checks covered both languages, startup and page switching, action dispatch and track editing. The Linux test suite passed with two macOS-only tests skipped.

## tsMuxer integration, playlist extraction and audio validation

2026-12-16 · Based on `4ede77a`

Windows, Linux, macOS and FreeBSD setup scripts build the CLI from the latest commit on the `Haruite/tsMuxer` master branch. Build caches and third-party notices record the source revision. Package checks verify the revision and required CLI options.

Disc Remux and Encode pass STN slots and ranges from the original playlist to tsMuxer. Compatible Remux rows share one extraction. Playlists and standalone M2TS files use the same JSON report for output paths, timing, audio properties, failed parts and repair counts. tsMuxer checks transport types and supplies timing for crop sampling and subtitles. This removed temporary playlists, directory links, connection condition edits, repeated cuts and PID-based retry groups.

Audio repair preserves authored gaps. The application reports extraction and decoding losses separately. FLAC validation compares the sample count of each interval with its PCM input. The duration-loss threshold applies only to AAC and Opus. One frame scan validates tracks with gaps after reconstruction without writing additional Wave64 files.

Windows and Linux builds of `d8142380` produced byte-identical elementary streams for two test ranges. One extraction of two ranges from an *Avatar: The Way of Water* UHD playlist produced two MKVs. All seven audio tracks in each file passed strict FFmpeg decoding. The four FLAC tracks matched the decoded DTS-HD MA inputs byte for byte. Continuous and sparse MKV samples retained their PCM hashes, and the extracted FLAC files passed `flac -t`. A one-sample difference in either direction triggered fallback. Other checks covered PID changes, an eight-second gap, selective retries, video pre-roll and native TextST timing.

## Disc extraction recovery and diagnostics

2026-12-17 · Based on `13fd828`

BluraySubtitle reads tsMuxer’s per-occurrence PMT recovery flags and structured codec conflicts. It reports recovered PIDs and groups failed selections by source. The native reader shares rebuilt video indexes across selections, trims trailing pictures in decode order and restores PGS state at range boundaries.

Windows Remux checks on the *Zootopia 2* UHD disc preserved Dolby Vision Profile 7 with its enhancement layer, FLAC and PGS. Frame comparisons on that disc and *Avatar: The Way of Water* verified the retained picture sequences at chapter cuts.

## Disc error logs and early audio endings

2026-12-17 · Based on `d44d956`

Blu-ray Remux, batch movie Remux and disc Encode can save tsMuxer findings and FFmpeg diagnostics together. The check reuses the cleanup or conversion decode and checks copied audio separately. An early audio ending now retains its actual length. Internal gaps and damaged final frames still receive repair. The bilingual settings and media guide explain the scope of the check.

Windows tests on the *Zootopia 2* UHD disc distinguished a short DTS ending from an internal gap and captured TrueHD decoder errors in both copy and conversion workflows. Disc Encode exported FLAC and DTS from separate playlists and saved the diagnostics in one task log. Automated checks covered failed extraction, decode reuse and batch logging. A full disc video Encode with logging remains untested.

## AAC encoder selection and timing

2026-12-17 · Based on `8ae7afb`

Disc and Remux-source Encode share an AAC encoder setting and channel-based rate selection. Auto now uses a target bitrate in place of FDK-AAC VBR 5. Explicit rates from existing configurations carry over. Windows desktop setup prepares qaac and CoreAudioToolbox separately from release builds. The bilingual settings and [comparison](../development/media-pipeline-and-tool-selection.md#aac-lc-speed-and-quality) explain encoder availability and the measured differences.

Windows checks covered desktop installation in an isolated folder, the FFmpeg 9.1 gate, M4A and Matroska output from *Zootopia 2*, and Matroska input with lossless audio. A four-interval test verified the AAC start positions after compensating for encoder priming. Full release builds and native Windows on Arm execution remain untested.

## Read-only Blu-ray DIY analysis and preflight

2026-12-17 to 2026-12-18 · Based on `7d6b105`

**Changes**

- Blu-ray DIY moved between Encode and Merge Subtitles while retaining its saved startup page identifier. The Disc preflight tab has its own progress bar and cancellation control. The bottom button continues to control the main task. Users can inspect tracks and locate findings during verification. The session log records commands, elapsed time and diagnostics. Copied reports include per-track hashes.
- Loading checks navigation files, playlists, CLPI and BACKUP copies. It indexes clip references from PlayItems, alternate angles and SubPaths, then probes each referenced M2TS once for its PMT. External IG menus use their own clip's PMT. The interface separates disc-wide source findings from the preflight results for the selected playlists.
- The PGS simulation distinguishes STN ordinals from physical PIDs. It finds a common PID across all main clips and alternate angles, excluding hidden streams, clock and program table PIDs, and assignments from other playlists that share those clips. Selection and PID changes update the preview immediately. The deep check reads each dependent clip once.
- The parser now preserves PiP stream references, reads 3D SubPaths, MVC streams and seek indexes, and compares SSIF sizes with the combined view sizes. Standard clips use tsMuxeR. Dedicated checks verify dialogue counts and PES lengths for standalone TextST subtitles and presentation times at indexed entry points for dependent MVC views. With [tsMuxer commit `a568fcc5`](https://github.com/Haruite/tsMuxer/commit/a568fcc5e91b5f0b53a74791a04ca98a28965a23), a partial final PMT is a warning only if it contains the fixed header and matches the start of an earlier CRC-checked map byte for byte. A replacement PMT must still be complete.
- DIY and Merge Subtitles share a libudfread reader for ISO input without mounting or extracting the disc. Subtitle merging copies only playlists to temporary storage and no longer invokes 7-Zip. All four platform builds include the library, license notices and a load check. The interface, README and [Blu-ray DIY guide](../wiki/Blu-ray-DIY.md) were updated in both languages.

**Linux disc tests**

| Disc | Scope | Result |
| --- | --- | --- |
| *Avatar*, *Avatar: The Way of Water* and *Zootopia* on UHD | Initial preflight of `00800` on each disc | The playlists contained 39, 41 and 38 main clips respectively, with no blockers. The first two discs had candidate PID `0x12A8` and the third had `0x12A7`. |
| *Zootopia 2* UHD | Joint selection of `00800`, `00801`, `00803` and `00804` | The 200 PlayItems resolved to 113 distinct clips. Preflight rejected `0x12A6`, declared only by other playlists sharing these clips, and suggested `0x12A7`. |
| *Frieren: Beyond Journey’s End*, volume 1 | Checking `00002` after switching discs | All 18 referenced clips supplied PMTs. Entering `0x1200` identified clips `00002` through `00005` as already using that PID. |
| *Medalist*, volume 1 | Deep check of `00001` | All five main clips and the external menu `00015.m2ts` passed. The menu's PMT confirmed IG PID `0x1400`. |
| *The Mummy* (1999), UK Blu-ray | Checking `00000` from both the ISO and extracted folder | Both inputs yielded identical inventories of 104 playlists, 133 CLPIs and 133 PMTs. The main clip and 36 standalone TextST clips passed. Adding a subtitle remained blocked because all 32 standard PGS PIDs were occupied and the PiP and TextST timelines required separate handling. |
| *The Boy and the Heron*, US UHD | Multiple angles and the Dolby Vision SubPath in `00200` | All three primary-angle clips and both alternate-angle clips passed. PID `0x12A7` was available in all five. |
| *Alita: Battle Angel*, 3D ISO | Deep check of both views in `00800` | All four base-view and four dependent MVC clips passed. Clips `00000`, `00004` and `00008` each produced one warning for a final PMT with 183 of 232 bytes present. Rebuilding the interleaved 3D output remained blocked. |
| *Billy Lynn’s Long Halftime Walk* UHD | Deep check of `00001` and a separate tsMuxeR write test | Preflight accepted a final PMT repeat containing 183 of 227 bytes and suggested `0x12AD`. Adding PGS at that PID to a temporary copy produced a complete 232-byte PMT. Read-back matched the elementary stream and PES header hashes, first and last timestamps and packet counts for all 21 original tracks. All 7,591 entry points passed verification. |

Automated checks covered matching ISO and folder inventories, source changes, alternate-angle PID conflicts, PiP references, TextST dialog counts and multi-packet PMTs. tsMuxeR regression tests confirmed that a conflicting map, an incomplete final PAT or insufficient room for the new PMT still causes failure. Linux Qt checks covered disc switching, live progress, independent cancellation and report copying. A frozen Linux reader opened the ISOs of *The Mummy* and *Alita*. Native Windows, macOS and FreeBSD package tests remain outstanding. The BluraySubtitle DIY page remains read-only. Full disc writing and SSIF reconstruction are deferred.

## Mixed Blu-ray folders and ISO images

2026-12-18 · Based on `673a326`

Merge Subtitles, Blu-ray Remux, Blu-ray Encode and batch movie Remux now retain a separate source path for each folder or ISO. The shared reader opens UDF members with libudfread and reuses a volume during each scan. The same file operations serve playlist parsing, clip timing, track selection and DIY checks. This removes the temporary playlist tree, its cache and the 5 GiB discovery threshold. tsMuxeR reads virtual paths directly. Merged subtitles stay beside the image, and the output check catches collisions with a same-named extracted disc before writing.

mpv opens an ISO playlist using its disc path and playlist number. For tools that need a seekable M2TS, a temporary loopback address exposes just the chosen clip. This supports SP playback and image export, frame strips, cropping and VPy previews. The editor writes changes back with the original task paths. Linux, macOS and FreeBSD drop 7-Zip from installation, packaging and verification. Windows keeps it for package creation and updates. Both languages now cover mixed inputs, preview requirements and output naming in the README, interface guide and messages.

**Linux verification with original discs**

- All three Qt pages loaded the two images and three directories in one scan per page. Four-second Remux samples from all five sources decoded successfully, including the UHD editions of *Billy Lynn’s Long Halftime Walk* and *The Boy and the Heron*.
- *The Mummy* (1999, UK) matched across the image and folder for 104 playlists, 133 CLPI files and 133 PMTs. The main video and audio hashes matched after Remux. Frame strips matched at 600 s and 7,021 s. A playlist extra, an individual M2TS and a PNG exported from the ISO. Mixed subtitle tests with a temporary directory copy verified offsets, placement and collision handling.
- *Alita: Battle Angel* (3D ISO) played in mpv. Remux and a mixed x264 batch with *The Mummy* covered the base-view transition in playlist `00800`. The VPy preview rendered frames and the time dialog located the IDR at the transition. A non-IDR start in the first clip produced identical AVC bytes and the same initial decode error from both source types.

The regression suite covers mixed-source identity and output safety. Tool-path and notice checks confirmed the Windows-only 7-Zip dependency. Native package and player checks on Windows, macOS and FreeBSD remain pending.

## Disc episodes and subtitle DIY

2026-12-18 · Based on `7fcc1d4`

Disc preflight switches between volumes and launches disc playback in mpv. Disc episodes shares the Remux series and movie modes, episode duration controls, chapter recalculation, automatic trimming and clip playback chooser. Subtitle DIY matches files by playlist or episode in the selected volume order and supports offsets and previews. Language selection uses the Encode control. TextST uses a face selected from the system font list. Identical video timelines share one assignment. Partial overlap blocks the selection. DIY has a separate settings page. Both interface languages, READMEs and [wiki guides](../wiki/Blu-ray-DIY.md) were updated.

Removed the whole-STN rebuild from CLPI. The new writer appends or replaces only the target PG entry. It reverses that edit and any new SubPath on a fresh parse to check the original MPLS byte for byte. SRT prefers a standalone TextST clip with a font. PGS pictures are cut to PlayItem windows. The tsMuxeR clip writer retains source PIDs and clocks. Checks cover untouched stream and PES header hashes, timestamps and entry points. Folder and ISO inputs both use a temporary output tree. Navigation, backups and stream mappings are checked across all volumes before publishing the set. The default enforces disc transport rates. With compatibility disabled the Haruite/tsMuxer software profile allows 256 Mbit/s and preserves timing and payload checks.

**Linux verification with original discs**

- All six episodes on the first volume of *Call of the Night* season two matched Remux for chapter bounds, timestamps and clip lists. Disabling trimming on the final episode offered both M2TS files. Selecting `00009.m2ts` opened and decoded it in mpv.
- The four volumes of *The Apothecary Diaries* season two split into 24 episodes. Qt checks covered batch matching, disc selection, reordering and single-volume reloads. Identically numbered playlists kept separate subtitles, languages and offsets.
- *Medalist* Japanese Volume 1 split into five episodes. Seeking to episode two in libbluray repeated the first episode's TextST cues because the video clock reset. Using PGS on such playlists put each episode's first displayed cue within one millisecond of its SRT time. Per-frame ASS effects reached the clip bandwidth limit. Sampling animation every four frames completed the full disc and passed read-back. The software profile retained per-frame animation and the original clock ranges on all five main clips.
- The *Billy Lynn's Long Halftime Walk* UHD playlists `00001`, `00506` and `00507` shared one TextST clip as PG14, PG12 and PG12. libbluray rendered the same opening cue on all three and mpv selected the added text track. The partially overlapping combination with `00508` was rejected. Launching mpv from preflight with Java 17 and the matching BD-J components started playlist playback and decoded a short sample.
- Selecting `00320` and `00322` in Qt produced a complete folder directly from the UK ISO of *The Mummy*. A second run combined the extracted folder and ISO as two volumes. Their `00322` playlists received TextST and SUP graphics respectively. libbluray rendered the first cue of each. Additional checks covered existing PGS replacement, retaining assignments after timing edits and cancellation during deep checks and copying without leaving a partial disc.

Automated checks cover timeline groups, clipping across boundaries, PG replacement, TextST read-back, output collisions and multi-volume rollback on cancellation. Full BD-J menu interaction, hardware players and other operating systems remain unverified. Menu redesign and interleaved 3D output remain out of scope.

## Parallel subtitle rendering and independent disc outputs

2026-12-19 · Based on `a453e6f`

Blu-ray DIY renders ASS to SUP across available CPU cores and merges frame ranges in timeline order. The execution button tracks rendering, tsMuxeR muxing and read-back. The log identifies reused deep checks. Each verified disc is saved immediately. A failed disc leaves later discs in the queue, and a final summary lists the reasons by disc number. Canceling keeps completed discs.

On Linux, rendering an animated ASS file with 20 workers produced byte-identical SUP output to the single-worker run. An offscreen Qt test used three volumes assembled from original clips of *Billy Lynn’s Long Halftime Walk* and *The Mummy*. The second volume had an ASS file without dialogue. The first and third passed subtitle track and timeline checks, and the UI displayed one failure summary. A separate test with *The Mummy* ISO verified muxing and read-back progress.

## Multiple subtitle edits and BD-J track selection

2026-12-19 · Based on `eef0ec0`

Disc episodes opens the track inspector in read-only mode. Subtitle DIY lists each original track once per timeline with one choice to keep, replace or delete it. Adding or duplicating creates a separate track. The list shows output ordinals, assignment status and reasons for read-only rows. Dragging rows preserves track, file and PID associations. The plan resolves replacements and deletions against original PG numbers, computes the final order for each MPLS and allocates PIDs for new PGS tracks. It checks references to the actual subtitle in shared clips and muxes each main clip once. Read-back checks subtitle order, removals, retained stream hashes, timing and backups. An isolated trailing TextST SubPath can be replaced from SRT or deleted. Both languages of the interface and guides were updated.

A Linux test on the complete US UHD of *Zootopia* deleted PG2, replaced PG3 and added two tracks together. All 95 main clips of `00800` through `00803` passed muxing and read-back. Each playlist exposed five subtitles and `00004` still exposed none. The menu fingerprint selected the shared table repair. The signed JAR passed verification against the output certificate. With libbluray and Java 17, menu playback retained PG5 across audio changes through all four playlists. mpv decoded a short sample from each. The original menu control did not reproduce the reported freeze. Hardware players remain untested. Tests on disc excerpts covered deleting all PGS, replacing and deleting TextST, and a Qt run that deleted different tracks on two volumes, matched new subtitles together and reused preflight results.

An order-only run moved Japanese from PG4 to PG1. libbluray found PID `0x12A3` first in all 152 PlayItems of the four linked playlists. mpv selected the new first subtitle and BD-J retained it across audio changes. All 153 M2TS files matched the source byte for byte.

## Primary audio DIY and combined track authoring

2026-12-19 · Based on `87be5b3`

The audio and subtitle editors share track lists, drag ordering, episode matching, destinations and batch execution. Playlist slots and physical PIDs identify source audio. Checks protect references from unchecked playlists, hidden streams, clock carriers and recognized BD-J links. Single clips and independent episodes accept 48 kHz AC-3 or DTS core. MKV and MKA extraction uses the selected stream and checks packet timing. The mpv preview switches between disc and external tracks. One mux job per clip applies both audio and subtitle changes, with read-back of the primary audio order, CLPI, PMT and retained streams. Both UI languages, READMEs and wiki pages were updated.

Linux checks used synthetic audio. On the UHD of *Billy Lynn’s Long Halftime Walk*, playlist `00505` received a DTS track from a dual-track MKA alongside PGS, with DTS moved to the first slot. The other 173 playlists remained unchanged. Short-clip copies covered MKV selection, replacement, deletion, order-only editing and a combined two-volume output. All six episodes on volume one of *The Apothecary Diaries* season two received AC-3 on `0x1102`, preserving hidden PID `0x1101` and its other playlist. Extracted audio matched the expected complete frames byte for byte, with the requested first-frame timing. mpv switched between source and external audio. A 125 ms delay on episode two caused a timestamp warning at the boundary. A zero-offset control did not. Playlist `00707` on *The Mummy* ISO was edited directly into a complete disc folder. Linked audio on *Zootopia* UHD stayed read-only. Automated tests cover shared references, PID allocation, ordering and frame trimming. Continuous audio across clips and hardware playback remain separate validation work.

## Menu-based main playlist selection

2026-12-20 · Based on `05974ea`

The scanner and DIY now use the same playlist scoring and selection rules. HDMV title jumps and menu buttons can identify an episode sequence. Supported BD-J project records distinguish the main feature, localized pictures and audio description. The disc inspector and scanner share index and playlist structure parsing, and navigation and PNG export share interactive graphics parsing. The fallback discounts repeated PlayItems in the mark and metadata terms that previously favored long menu loops. The bilingual guides cover initial selection, episode order and localized picture variants.

Remux and Encode generate filenames in the displayed episode order and retain manual names by playlist path and episode position. The playlist table’s **Prompt** column distinguishes on-screen text from audio language. Tooltips use the same angle and clock information as DIY to identify matching timelines. The scanner reuses the parsed MPLS header for chapters, structure and track selection. The GUI showed two angles on two PlayItems of *The Boy and the Heron* and a secondary video and audio pair on *The Mummy*.

The playlist and track views share audio labels scoped to the source playlist and STN slot. Menu-identified audio description carries over only when all clip and PID references match. On *Zootopia 2*, the audio in `01309` matched the fifth primary audio slot of `00800` across all 50 PlayItems. The four volumes of *The Apothecary Diaries* season two yielded seven separate commentary candidates based on episode windows, chapter marks and alternate audio.

On Windows, the GUI selected 9 and 3 episodes from the two *Outburst Dreamer Boys* volumes. All 30 menu PNGs matched the previous output byte for byte. Nine movie sources loaded, including both a folder and an ISO of *The Mummy*. Frame comparisons in *Zootopia 2* confirmed four languages of on-screen text. Disc metadata checks identified the episode order on all three *Hero Mask* volumes and two distinct cuts of *Black Hawk Down*. A GUI fixture reproducing the 24-episode sequence verified numbering and manual names after selection changes. The test suite passed with five platform-specific skips. Dynamic Java navigation and unresolved player state remain outside the static reader.

## Playlist display order and menu labels

2026-12-21 · Based on `cbd7cdf`

The source table lists MPLS files by filename. Episode planning reads the disc order shown in the Prompt column. Menu inspection and PNG export share interactive graphics object assembly. The reader compares normal-state button shapes with locally rendered words and links them to navigation targets. The table distinguishes identical MPLS files from matching timelines and checks the interactive composition before indicating that a copy omits a pop-up menu.

Built-in glyph samples identify menu titles for playlist buttons and consecutive mark ranges on chapter pages. Remux and Encode match titles by source, playlist and chapter. Standalone SPs use the original bonus button captions. Windows GUI checks covered 12 episode and 10 bonus titles across both volumes of *Call of the Night* season 2, plus 12 English episode titles including the OVA and three bonus titles on *Outburst Dreamer Boys*. Manual filenames survived deselecting and reselecting a volume and changing the volume order.

The Windows GUI identified the OVA, clean opening and clean ending on *Outburst Dreamer Boys* volume two. Both volumes had nine pairs with and without pop-up graphics. The second volume's main menu exported 24 identical PNGs before and after the change. Four *Zootopia* playlists matched byte for byte. A 24-episode *Hero Mask* fixture retained the authored order and manual filenames across selection changes.

## Menu OCR and single-episode NC versions

2026-12-21 · Based on `cbd7cdf`

Disc scans assemble HDMV menu pages by position. Navigation distinguishes the top menu from alternative interactive branches and links headings to consecutive marks across pages and columns. Remux and Encode omit the volume suffix when an episode has a matching title. When a credit switch agrees with the replacement PlayItem, both workflows share an independent SP row with the original playlist interval.

Windows checks scanned 196 Blu-rays and skipped four DVDs. The additional branch checks located the remaining 12 top menus without changing the main playlist selections. The Python 3.15 scan matched at least one usable episode or playlist title on 156 discs. The six *WIND BREAKER* season 2 volumes produced 12 regular episode rows and four NC episode SPs. The episode 17 NC remux retained six chapters. Its encoded video slices and decoded PCM audio matched the replacement clip by checksum.

The application runs the PP-OCRv6 detector and recognizer in the scan worker with OpenCV. The model installer extracts these two models and their license from RapidOCR. The source and playlist table sizes each disc by its playlist count. Filename tooltips show the original text regions, including on a cache hit. Menu SPs use the Menu label.

The Windows x64 package passed its verification script. A Windows 7 SP1 guest running the compatibility interpreter loaded OpenCV 5.1.0, read an MPLS from a UDF image with a non-ASCII path using libudfread 1.2.0, and issued and parsed a PKCS#7 signature with cryptography 42.0.8. Linux x64 builds of the package probe passed with both the headless wheel and the reduced OpenCV extension. The reduced extension avoids shipping duplicate media libraries.

## Per-disc playback and output naming

Auto-detection combines volume metadata, menu navigation and playlist timing. The GUI uses one ordered output table for series and movie cuts. Each movie keeps its chapter interval through the Remux and Encode request. Matching an SP to a main output now checks the type of that disc, so a movie cannot inherit episode attachments from a mixed batch.

Filename templates separate single-work and mixed inputs. Main names retain the OCR fallback and manual overrides. Standalone movie SPs can follow a renamed main output. Windows checks covered a mixed series, movie and bonus disc, movie chapter edits, and SP-only Remux and Encode preflight. A chapter-only Remux produced a 66.696-second MKV for a 66.650-second window, with H.264 video, three audio tracks and a PGS subtitle track.

## Automatic episode boundaries

Remux, Encode and Blu-ray DIY share playlist chapter ranges derived from menu jumps, PlayItem joins and recurring chapter patterns. The duration estimate for a playlist without reliable boundaries can use other selected volumes of the same series. Multi-row chapter panels retain the printed episode number and title in a single preview.

Windows GUI checks covered 15 discs across three series. All 65 Remux and Encode time ranges matched the source episode intervals after trimming. DIY produced the same episode counts per volume. Checks also covered switching to a manual duration and back, editing an extended premiere, loading a partial subtitle folder and displaying all 16 title previews on a five-disc set.

## Episode labels across menu layouts

The navigation reader follows chapter and PlayItem jumps, including episode buttons that open a separate chapter page. Verified play-all intervals can inherit titles from individual playlists. The OCR reader checks split captions and uses small glyph samples to distinguish outlined letters. Filename generation preserves fractional labels without advancing the regular episode counter.

A Windows Remux GUI scan of 115 discs produced 318 series rows with matching output intervals and menu previews. At a 90% threshold, 243 rows used episode titles and 75 used the printed ordinal alone. Checks of two series confirmed the transitions from 3.5 to 4 and 18.5 to 19.

## Menu evidence and SP selection

The working tree updates disc scanning, SP defaults and image export. HDMV navigation now recognizes both conditional chapter-link layouts and follows explicit extra buttons on shared pop-up pages. A chaptered leading logo can precede a complete episode index. A verified pair of broadcast and video edits keeps separate headings. Music programs can remain whole, and explicitly labelled bonus collections no longer receive a main playlist.

Automatic still selection previously overrode exclusions based on content. The SP worker now reuses decoded samples for OCR and checks notices, blank placeholders, duplicate playlists and missing clips before applying defaults. Movie batch planning shares the content filter. Interactive requests retain the visible checkboxes. The bilingual guides and translations describe the SP prompt, manual selection and image naming. Gallery and IGS exports share filename sanitization with menu captions.

Windows checks covered 435 readable Blu-ray sources and 5 skipped images. The scan matched menu artwork to 806 series ranges. Focused Remux and Encode checks covered original title previews, manual overrides, and restoration of scan defaults. Temporary PNG exports verified IGS states and gallery headings. Automated checks covered chapter alignment, notice recognition, the unit suite, translations and split contracts. Full-length playback and exhaustive manual OCR review remain unverified. Java menu execution and ambiguous title assignments remain outside this change.

## Movie commentary and trimming

The working tree extends the shared Remux and Encode attachment plan to explicitly selected movie commentary. An exact match to one selected movie reuses its output and time range. Removing a series-mode provider also removes stale track selections for that provider. The trim control now applies to movie ranges, including external track placement in Blu-ray DIY. Selection status and its reason appear on the SP checkbox. The bilingual standards, guides and interface text describe the matching and selection rules.

Windows checks covered mixed input, changes of disc type and two commentary playlists for one movie. A temporary Remux sample retained both original audio streams with matching decoded checksums. Encode checks covered the output plan. A full movie encode was not run.

## Menu chapter titles and batch export

Chapter captions use the original playlist and mark number independently of episode selection. The reader can also match a track playlist to the source interval of a chapter in a play-all program. Workers receive the accepted titles, template and manual edits without carrying menu images. Disc Remux, Encode and standalone chapter export share the same mapping from cut intervals to named chapters. Template numbering restarts after each split, while manual edits remain keyed to the original chapter.

Windows checks covered navigation on 435 discs and both export scopes across four volumes. MKVToolNix accepted the OGM TXT and Matroska XML exports. A 30-second Remux sample retained a manual chapter title and the menu label at the next mark. Encode checks covered the output plan.

## Disc track names

The working tree connects menu evidence to the track editor and the shared disc muxer. HDMV stream commands, commentary shortcuts and supported static BD-J resource layouts supply candidate names. Names follow the source playlist and STN slot through attachments and conversion. Scoped commentary names follow the matching episode intervals. The GUI keeps the images and sends only accepted names, intervals and edits to the worker. The muxer verifies the resulting track names. The bilingual guides and interface describe review and editing.

Windows checks covered disc metadata, the track editor, Remux and Encode plans, and MKV readback of short samples with manual names, attached commentary and converted audio. Tests cover conflicting menu labels, provider identity and episode boundaries. Unresolved menu assignments remain available for manual review. The reader does not execute BD-J code. Full-length encodes were outside this check.

## Disc metadata, conservative trimming and track inspection

Disc scans retain localized title candidates, cover previews and evidence for short boundary clips. The episode planner can still use structural boundaries to estimate episode length. Output windows use only confirmed cards or black clips, and manual cuts take priority. Remux and Encode capture per-disc cover choices and preserve edited filenames. Track inspection uses cancellable reads keyed by the selected clip and matches streams by physical PID, including the AC-3 stream carried with TrueHD.

Windows checks covered real disc folders and ISO metadata, movie and episode cuts, track changes across PlayItems, and Remux and Encode plans. Short MKV samples verified JPEG, PNG and omitted attachments. Tests cover protected episode edges and localized artwork selection. Full-length encoding was outside this check.

## Disc extras and automatic track selection

The working tree replaces clip-count and duration shortcuts with shared category, language, format and purpose filters. Desktop Remux, disc Encode and batch movie Remux share media probing and ranking. Per-output compatibility checks ignore excluded clips. Verified pairs of menu programs can replace an incompatible play-all. The editor retains the original slots and manual choices across changes to the filters. The bilingual settings, README and disc guide explain the defaults.

Windows checks included the playlist inventory of 415 discs with main content, desktop and batch job comparisons, and short MKV samples of mixed sample rates, commentary and multilingual audio. Regression tests cover source ranges, play-all matching, language aliases, ranking and attachments. Full-length processing and cross-platform playback remain unverified.

## Static disc navigation and playlist evidence

This working tree change replaces the single top-menu branch with a shared inventory of HDMV and BD-J entries. A bounded interpreter resolves register-based buttons, chapter targets and stream choices. Player preferences apply at scan time. Validated project resources, volume and chapter metadata, and the predominant audio and video formats help distinguish versions. Disc details, playlist tooltips and track inspection expose the evidence. The English and Simplified Chinese interface, README and disc structure guide describe these choices.

Windows checks compared 435 discs with the previous scan, including ISO images. The default disc types and main selections were unchanged. The initial scan identified 408 top menus, up from 399. Following post-splash commands and checking project references identified another 11. Five discs played directly, one used random menus and ten had a likely background identified by its loop structure. Checks included language branches, concert and episode chapter labels, a desktop Encode plan and a four-second MKV remux using only backup playlist and clip information files. The inspector moved into the disc and playlist context menus. Time edits update coverage in place and reuse SP probes. Checks included Remux and Encode time changes, vertical chapter panels and 22 warning playlists. Tests cover unresolved branches, conflicting metadata, backup report identity, stream choices, reversible coverage and mixed warning reels. Java execution, full menu playback and full-length encoding remain outside this change.

## SP picture recognition and reuse

The working tree separates ordered track selection from picture decoding for desktop and batch scans. A bounded pool prepares frames, including gallery items. The scan thread owns OCR and the persistent evidence cache. Cached results retain previews and still export formats while current filters determine which tracks and extras to keep. The bilingual settings, README and disc guide cover the optional recognition switch.

Windows checks included UHD folders, an ISO image, a 72-image gallery, 22 warning playlists and Remux and Encode job plans. Repeated scans reused the picture results. Tests exercise source changes, cancellation and failed reads. Other operating systems and full-length processing were outside these checks.

## Optional encode downloads and source distribution

The Encode page checks per-user VapourSynth scripts, verifies upstream content and applies compatibility changes before replacing individual files. The original havsfunc uses vsutil. VPy and getnative use the same directory across application updates. On Windows, qaac setup shares Apple signature verification and CoreAudioToolbox extraction with the desktop installer.

Each native build records its component versions and source references. The source workflow matches these records by project commit, deduplicates upstream archives, and includes the checkout and build recipes. The release workflow verifies and attaches the source archive alongside the binary packages. Packaging checks cover license files, source records and the exclusion of downloaded filter scripts.

Verification covered Windows x64 packaging, script download and repair, VSPipe output on Windows and WSL, and AAC encoding with the downloaded qaac runtime. Local archive trials used a Windows build and representative input records for the other targets. These checks did not publish a release.

## Playlist marks, output previews and angles

This working tree separates HDMV mark addresses from chapter numbers. Chapter grouping, scoring and export count entry marks. Menu jumps still address the full table. The timing view and frame search use the STC referenced by each clip and angle. Episode previews now use the same playlist and time range as the output, replacing the single-clip prompt for playlist rows.

Remux and Encode capture the selected angle for each playlist. Users can select full alternative angles or just the changed intervals in SP. The scanner records why each main playlist was selected and can place explicitly labelled standalone bonus episodes under SP. The English and Simplified Chinese interface, README and disc and developer guides cover these controls.

Windows verification included folder and ISO chapter exports, regular and NC episode previews, OVA selection, both angle choices in the interface, mpv frame comparisons and short MKV exports checked with MKVToolNix. Regression tests cover raw jumps, multiple STC sequences, distinct angle jobs and menu priority. Multi-clock verification used constructed control files. Full-length encoding and playback on other platforms remain unverified.

## Secondary presentations and BD-J menu analysis

The working tree preserves subclip identifiers and secondary STN references, checks navigation destinations against PlayItems and STC bounds and separates PiP video from mandatory feature video. The export dialog captures auxiliary selections before extraction. Asynchronous streams can use the independent SubPath clock added to tsMuxer. The older CLI can still export an exact whole-clip audio match.

Static scans remain independent of the optional Java process. A trusted disc session displays menu graphics and playback events through an external BD-J runtime. The Windows and Linux desktop scripts have opt-in installation options. The bilingual controls, README and disc guide cover setup and operation.

Verification used folder and ISO PiP extracts, DTS Express, TextST, an independent slideshow audio presentation and a byte-for-byte menu copy. A Linux session exercised actual BD-J key events and title transitions. Native Windows and macOS Java menu execution remains unverified.

## Bundled mpv on Windows and macOS

Standard Windows builds stage one shared FFmpeg SDK for the player, encoder and probe. The Win7 build retains its static tools. The macOS build links mpv to the existing media libraries and relocates the native player and uosc helper with the signed runtime. Both platforms reuse the Linux menu translations, shader profiles and available VapourSynth filters. Editable settings live beside the application configuration. Build records include the player and controls for corresponding source publication.

Standard Windows and macOS builds compile CCD, BM3D and RIFE and include the RIFE model. Menu generation and playback share plugin lookup rules. Updates refresh only unmodified preset menus and helpers.

Windows caches mpv, uosc and downloaded shaders separately. Setup migrates compatible components from the old combined archive and regenerates controls from the current scripts, menus, configuration and installed VapourSynth plugins. Windows x64 checks confirmed that migration and subsequent resource or verification changes preserved the mpv and Ziggy binaries.

Windows x64 and ARM64 package checks covered shared DLL resolution and VapourSynth playback in an isolated environment. The ARM64 check exposed a missing player dependency when a runtime DLL was available only to another tool. Windows x64 testing also covered cache restoration, settings persistence, HDMV startup, an episode range in a multi-episode playlist, seeking inside an ISO and different frames at the same timestamp on two UHD angles.

The Intel macOS workflow verified the signed archive after relocation, shared FFmpeg load paths and playback through VSScript. Apple Silicon verification could not start because GitHub had no available hosted runner.

## Demux, track assembly and encoding from Remux

Demux reuses Blu-ray Remux track processing and supports audio-only or subtitle-only extraction. A single-track MKA preserves gaps in segmented audio, with the initial delay recorded separately. Track assembly groups files by relative directory and output name, recognizes common BluraySubtitle, eac3to and DGDemux filenames, and distinguishes unchecked tracks from companion files.

Remux and Encode share editable output paths. Encoding from Remux scans MKV and MKA files recursively in a worker and stores selections by Matroska track ID. Source changes invalidate old selections. Chapter and attachment edits apply only to the output.

Blu-ray and Remux jobs encode selected videos individually, pair enhancement layers with their bases and skip video processing when none is selected. Windows checks covered selection, offsets and outputs without video on two-video MKV and M2TS inputs. Both MKV video timelines matched their sources frame for frame. A dual-layer disc and separate-layer MKV also verified base-layer encoding and RPU injection.

A Windows comparison of direct Remux and a Demux round trip covered three episodes and ten bonus videos. Track metadata, chapters, covers, relative paths and all audio and video packet timestamps, durations and payload hashes matched. Further checks covered segmented AC-3 delays and gaps, identical names in separate folders, companion files and input integrity after x265 encoding and MKA processing.

## Disc episodes, file matching and chapter timing

Blu-ray Remux, Encode, Merge Subtitles and Add Chapters share the logic for creating and editing episode ranges. Matching subtitles and MKVs after splitting keeps later ranges intact when files are missing or extras are present. Remux and Encode now match subtitle filenames without parsing each file for duration. Manual assignments follow the playlist and episode position. Archive paths identify subtitle versions. Merges group subtitles by playlist and suffix. Menu parsing preserves fractional episode numbers and `TRAILER` on chapter buttons.

Episode cuts and chapter marks share a timeline labeled with edited or recognized chapter names. Without disc video, adjustments snap to chapter marks and clip boundaries. With video, the editor uses decoded presentation timestamps. Marker edits leave cuts and subtitle offsets unchanged. Shorter MKVs omit only out-of-range marks.

Chapter parsing and disc navigation share the BD-J feature mark table. Cross-checking it against BACKUP filters mislabelled link points while preserving raw menu indices. Each of the five feature playlists on the Zootopia 2 test disc has 13 chapter entries. The default blank final chapter filter leaves 12 chapters on each playlist without changing the audio or video range.

With automatic trimming off, all four pages produced identical ranges for the 24 episodes across eight Back Arrow volumes. Other checks covered standalone PLAYLIST folders, eight reduced volumes, multi-version subtitle archives, missing episodes, four AI-Raws releases and frame stepping across clips. Ubuntu testing verified 7z subtitle extraction with bsdtar.

mpv and mpv-lazy share a Lua loader that matches merged subtitles by active MPLS number. Subtitle selection stays local to playback, and title changes remove only tracks added by the script. Windows checks covered BDMV, both ISO naming schemes, switching to embedded subtitles and episode offsets.

## MKV chapter editing, undo and external playback

In-place edits can replace chapters or keep the original editions. Undo evolved from XML restoration to exact byte restoration. The editor stages mkvpropedit changes in a sparse file and saves overwritten ranges and the original length. Editing and undo verify only affected ranges and checkpoint each restored file. Whole-file hashing is confined to tests.

External chapters use PBF by default, with FFmetadata and Matroska XML available separately. The mpv and mpv-lazy script reads PotPlayer bookmarks and XML directly for each playlist entry. Explicit chapter files take priority.

On Windows, both edit modes restored the original SHA-256 of all 25 MKV copies after undo. Additional tests covered growth, truncation, interrupted undo, damaged backups and external changes. Both mpv players matched the names and times of 143 bookmarks. PotPlayer displayed multilingual titles and millisecond timestamps.

## Blu-ray 3D Remux, encoding and mpv playback

MVC dependent views follow their base videos. Native 3D Remux stores each pair in one block. Encode offers 2D, side by side and top and bottom. On Windows, the Alita 3D ISO yielded 175,439 frames and 37 chapters for the full main title. All 92 dependent clips were excluded from SP. Both views' slice hashes matched the disc over the 5,002 frames of the first chapter across a clip boundary. Side-by-side video payloads matched between the disc and native MKV inputs.

mpv uses a seekable local video track for on-demand MVC playback. The original input supplies audio, subtitles and chapters. Windows checks on the same ISO and the full native MKV covered long seeks, PlayItem boundaries and swapping eyes. Sampled stereo frames matched between sources. Screenshots from `gpu-next` verified PGS and external text subtitle placement in both eyes.

## mpv timeline thumbnails

uosc uses the bundled thumbfast adaptation. The preview process opens the active disc playlist and angle and discards stale images on title changes. Windows comparisons covered direct playback, title selection from the menu, seeks across clips, both angles of a UHD title, tone mapping and single-eye MVC previews. Linux checks covered repeated seeks on the same playlist.

## Per-track timing in Encode

For both disc and Remux inputs, Encode shows audio and video delays relative to the main video and shifts subtitles as a whole. Encode shifts frame timestamps directly, moves each segmented track once and compares adjusted timelines during audio deduplication. Windows checks using the same clip from volume 1 of The Apothecary Diaries season 2 and its Remux produced matching video, audio and PGS start times and retained all 279 frames.

## Chapter and attachment editing for Remux input

The editor preserves chapter editions and nesting in Matroska XML and supports frame selection for video files. Attachment replacement and deletion use the original attachment IDs. A Windows batch re-encoded all 34,095 frames of *Sword Art Online Alicization* episode 9 from HEVC to H.264 and processed the MKA for *Durarara!!* episode 1. Both outputs kept their source durations. The extracted chapters, timings and attachment contents matched the edits.

## Encoding Demux track files

Encode and track assembly share directory scanning, grouping and output planning. Encode reads each selected elementary video directly. The default VPy uses the frame rate in the filename when available. Audio conversion splits single-track MKA files at timestamp discontinuities and preserves the gaps when muxing. Windows checks used chapter 8 of *Stars Align* episode 2. After resolving chapter clock rounding against the IDR timestamp, direct Remux, disc encoding, track assembly and encoding from Demux all produced 2,207 frames. The last two outputs had matching decoded audio hashes and chapters, with at most 1 ms between corresponding video timestamps.

## Disc preflight and Blu-ray error logs

Manual preflight covers all checked playlists. Writing checks only edited playlists and their dependencies. External subtitle and audio checks precede transport scans. Verified clips are reused across selections and after cancellation. The Blu-ray error log uses existing navigation and track checks and is created on the first error. Windows checks covered 50 volumes, rejection of damaged SUP and AC-3 files and reuse after cancellation. Editing and reverting 112 padded playlists from a 15-volume collection restored every file byte for byte.

## Multi-playlist DIY and output verification

DIY separates each playlist’s assignments from the physical write plan. Identical timelines can have independent settings, and slots remain editable across PID changes. Automatic PID allocation protects streams used by other playlists, including backup-only lists. Continuous AC-3 and DTS core files split at frame starts. Menu analysis reuses title, button and version information. Each BDMV folder or ISO image comes with a separate comparison report. Both interface languages and guides were updated. Windows checks used Zootopia to verify assignment changes. Two playlists on The Godfather Coda UHD referenced four clips five times, with one deep check and one mux per clip. AC-3 frames extracted after four multi-clip writes matched the input byte for byte. The first RE-MAIN volume’s ISO retained matching digests for all 41 unedited playlists. Hardware players and dynamic menu selections still need playback checks.

## Interface language files

The application indexes the built-in English strings by line number. Widgets retain the source row even when several labels share a translation. The migration removed 196 unused messages and five duplicate entries. All 2,190 retained pairs matched the previous output. The editor in Settings allows independent language selection on both sides and saves only changed files beside the configuration. Blank source rows reserve their line numbers. Short files inherit missing entries and longer files retain the extra lines on save. English edits leave the source index intact. Windows checks covered switching three languages on all five pages, saving and restoring both sides, and reopening with identical English labels. The Windows x64 package passed verification.

The mpv menu, script messages and uosc controls now use a separate set of line-aligned files. The editor checks both groups before saving. The migration retained all 130 menu translations and removed the old two-column file. Tests with mpv in English, Simplified Chinese and French verified that editing a chapter label preserved other uosc translations, menu commands and shortcuts. The Windows x64 package reloaded both sets of edits after a restart.

## Offline interface translation

The language editor now keeps installed files, imported or generated originals, and personal edits separate. It creates new interface and mpv translations together after review. The desktop application runs LibreTranslate's Argos tokenizers and CTranslate2 directly. Translation models are downloaded per direction and reused offline. Templates are translated in context, with a fragment retry if a model loses a formatting field.

Windows x64 checks covered direct translation from English to French, translation from Simplified Chinese through English to French, and model loading under a non-ASCII configuration path. A packaged run verified saving both drafts, switching languages and restoring the generated originals after restarting. Tests cover interrupted transfers, a mismatched language pair and conflicting files.

OpenCC converts between Simplified Chinese and three Traditional Chinese variants, including regional vocabulary for Taiwan and Hong Kong. The editor can also preview a conversion into an existing language. Checks with networking disabled covered all 12 directions for interface and mpv files. English to French and Hong Kong Traditional Chinese to French were tested with real LibreTranslate models.

The LibreTranslate runtime now installs on demand in an interpreter- and architecture-specific cache. Windows and Linux packages exclude its native libraries. Intel macOS and FreeBSD builds publish separate archives for components without compatible wheels. The installer verifies downloaded archives and records a cache only after the modules load. Windows x64 package checks covered offline OpenCC conversion, cancellation during engine download and first-use translation of both language files.

The documentation reader and language editor share translation progress, cancellation and download checks. The reader prefers bundled editions and translates prose fragments in memory. Checks on 16 Simplified Chinese pages preserved links, code, images, tables and heading anchors when converting to Taiwan Traditional Chinese. An English wiki page was translated into French with a real model and again offline.

## Blu-ray text translation

Volume titles, menu captions, track labels and chapter names previously went straight from disc analysis to naming templates. The desktop and batch workflows now translate distinct strings before formatting and retain the original evidence for playlist selection. The translation worker and download verification are shared with the language editor. Cutlet reads UniDic Lite from a separate on-demand cache. Both interface languages and guides cover field selection and pronunciation corrections.

Checks covered translation routing, interrupted downloads, the Windows x64 package and both wheel and source installations on Ubuntu. A short remux verified the converted chapter and track names in the resulting MKV.

## Disc menus, track labels and bonus content

This change corrects the CLPI aspect ratio, dynamic range, color space and HDR10+ flag for HEVC. Playlist and track readers now share a single BD-J project inventory. Blank-end checks, menu analysis and DIY preflight reuse clip indices and control files during a source load. Naming, translation and automatic selection use menu labels checked against the disc tracks. Disc details now include production credits, identifiers, chapter previews and mismatches. The English and Simplified Chinese interface and wiki describe the new categories and selection rules.

On Windows x64, unclassified entries fell from 571 to 301 across 1,183 bonus rows on 12 movie discs. Checks covered 27 HEVC entries from 21 UHD inputs, 91 chapter thumbnails from four discs and reuse of deep checks for two groups of shared clips. Automated tests cover a replaced soundtrack and physical subtitle mapping across playlists with different slot orders. Content sampling remains available where menu evidence is insufficient. A BD-J menu hint alone cannot establish forced display for a complete subtitle track.

## Multiple disc inputs in Remux and Encode

The shared tables previously held one input. Each input now retains its own disc, main and SP tables, track selections, subtitles, names and encoder settings. Inputs are scanned in sequence and switching tabs reuses the results. Task rows and tabs share one execution order. Moving either keeps edits with the task, and selecting a row switches the main window to its editor. The editor retains the original tables until a replacement input loads successfully. Before launch the GUI captures requests in tab order and checks for output collisions across tasks. A shared worker runs each request with a separate service instance and groups errors and warnings by task. The execution button shows equally weighted overall progress and current task progress. The movie batch Remux script and its dedicated scan and naming paths were removed. Both interface languages and guides were updated.

On Windows, a two-volume folder and a single UHD movie verified task grouping. Short playlists from two discs exercised main and SP-only outputs in separate two-task Remux and x265 Encode runs. FFprobe reported 24 frames and 1.001 seconds for each main output. Reordering rows and tabs verified execution order and output paths in both workflows. Automated checks cover cross-task collisions, continuation after failure and cancellation. The full suite passed with platform-specific skips.

## Blu-ray source intervals and standalone stream scanning

Main playlist ranking and SP duration filtering now merge overlapping ranges by clip and clock using the same calculation. The background scanner and SP table rebuild share track probing, timing and selection evidence for standalone M2TS files. The redundant playlist search for unreferenced clips was removed.

## HDMV episode boundaries and SP selection

The reader checks menu jumps against chapter marks and source intervals to identify episodes while preserving playback order across playlists. Remux and Encode attach uniquely matched commentary tracks to their episodes and list alternate picture cuts, interleaved audio dramas and verified voiced copyright notices as separate SPs. Output plans were verified on nine discs across two series.

## Episode and bonus menus across playlists

The reader now checks numbered jumps and menu chapter tables independently of PlayItem boundaries. It matches play-all titles to complete source sequences, reads separate chapter menus and distinguishes compilations from their individual extras. For episode chains with incompatible audio joins, it can select exact standalone programs in the original order. GUI output preflight passed for 138 Blu-ray folders and ISO images in 32 groups.

## MP4 output for Remux and Encode

Remux and Encode share a container selector with MKV as the default. Each video row reserves both destinations when MP4 is requested. MKVToolNix supplies the video timeline and FFmpeg writes a private MP4 for verification. A failed check retains MKV and reports the reason on the output filename. Encode also accepts MP4 as Remux input. Tests covered 138 disc inputs, paired AVC fields, delayed audio, chapters, Dolby Vision and fallback without overwriting existing files. See [MP4 muxing tests](../development/media-pipeline-and-tool-selection.md#mp4-muxing-tests).

## Ordered chapters and shared video editions

Remux and Encode automatically group authored playlist versions and camera angles by physical clip and clock. Ordered Matroska editions can share footage in one file or use Segment UID links. Encode can expand one edition or retain the set. A full creditless episode expanded to the same 34,312 video frames as the standalone playlist. Two episodes also shared LPCM commentary after checks of the chapter clocks and decoded program samples. FLAC packet boundaries follow the video frame grid where the sample rate permits it to avoid losing audio on ordered seeks. Shared text subtitles are mapped between playback and storage times. Expanding one edition also clips embedded text cues at scene boundaries. Linked Profile 7 samples retained both angles and all video frames across the tested joins.

## BD-J menu artwork and playback tracks

The scanner follows menu actions, Java image arrays and atlas rectangles to associate chapter captions and track labels with playback positions. It shares the image reader across layouts. Individual track comparisons replace whole-table rejection when a disc has been reauthored. Navigation tests cover missing images and reordered streams. Scans covered 23 local BD-J inputs, with audio and subtitle PIDs checked against mpv for two reauthored films. See [Menus and track names](../wiki/Blu-ray-Disc-Structure.md#menus-and-track-names).

## Linked MKV segments for format changes

Disc Remux and Encode share a planner that splits selected STN slots at format changes within each output. It reuses the ordered chapter and subtitle timelines across files, checks the rendered tracks before joining and reserves companion names before writing. Short extracts from five concert discs covered the 96 to 48 kHz LPCM transition. With one of these extracts, mpv kept the same selected audio track after both Remux and x264 encoding. Encoding to Opus produced a single 48 kHz MKV.

## BD-J episode order and bonus classification

The scanner uses numbered OnQ playlists and localized image resources for episode order and titles. Menu state files also supply playlist roles, chapter targets and track controls. A navigation test covers different episode lengths and duplicate base-layer versions. Disc scans confirmed four ordered episodes, localized credit sequences and equipment notices.

## Regression samples for Blu-ray disc analysis

The [Blu-ray disc survey](https://sbx.mysmy.top/docs/%E5%8E%9F%E7%9B%98%E7%89%B9%E6%AE%8A%E6%83%85%E5%86%B5%E7%BB%9F%E8%AE%A1-20270102-1541/%E5%8E%9F%E7%9B%98%E7%89%B9%E6%AE%8A%E6%83%85%E5%86%B5%E7%BB%9F%E8%AE%A1.md) of 2 January 2027 covers 198,140 playlists across 9,033 discs from 3,440 torrents. The [accompanying CSV files](https://sbx.mysmy.top/docs/%E5%8E%9F%E7%9B%98%E7%89%B9%E6%AE%8A%E6%83%85%E5%86%B5%E7%BB%9F%E8%AE%A1-20270102-1541/) identify samples with episodes split across files, multiple episodes in one file, mixed HDMV and BD-J navigation, or PID changes within a track. Most samples contain only the disc structure and selected media clips.
