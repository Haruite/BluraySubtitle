# Code Modification Standards

English | [简体中文](code-standards.zh-Hans.md)

## 1. Authority and Applicability

These standards are mandatory for all repository changes. Resolve conflicts between repository documents and code in this order:

1. these standards;
2. product behavior described by `README.md` and `README.zh-Hans.md`;
3. implementation details.

Explicit requirements for a particular file or workflow take precedence over the corresponding general rules; product exceptions are collected in section 10.

Keep both language versions of these standards synchronized, and record confirmed rules before or with code that relies on them. Follow section 7 for documentation maintenance. Refactoring or major changes require new [English](../refactoring/refactoring-history.md) and [Simplified Chinese](../refactoring/refactoring-history.zh-Hans.md) history entries; ordinary changes need no entry. History is not a source of requirements.

## 2. Simplicity and Consistency

- Use the simplest correct implementation; remove duplicated, contradictory, unreachable, or unnecessary logic within the change's scope.
- Add validation or abstractions only when needed for the change's confirmed requirements. Prefer structural or literal checks; use strict regular-expression matching only when the format itself is required.
- Validate each fact at the boundary responsible for accepting it. Repeat a check only when its inputs or relevant external state may have changed.
- Account for the size of Blu-ray media when designing operations. Limit reads and processing to the required tracks and ranges, reuse available results, and avoid unnecessary scans, repeated probing, and redundant reads, writes, or temporary copies.
- Share one implementation of common behavior; similar-looking code alone does not justify coupling unrelated workflows.
- Prefer one function per cohesive operation. Avoid trivial forwarding helpers or arbitrary splits, and do not merge unrelated responsibilities just to reduce the function count.
- Keep imports, type annotations, exception handling, and formatting consistent with the surrounding module.
- Retain compatibility wrappers or facade APIs only for in-repository callers or confirmed requirements.
- Catch broad exceptions only at deliberate GUI/worker or best-effort cleanup boundaries. Handle the failure explicitly without hiding invalid configuration or failed execution.

## 3. Source Language, Comments, and Names

- Use English for Python string literals, code comments and docstrings. Language filenames such as `简体中文.txt` retain their native names.
- Explain important domain rules, non-obvious calculations, ownership boundaries, and intentional exceptions in comments; omit comments that only restate obvious code.
- Name variables, functions, classes, and fields for the domain values or operations they represent. Conventional short indexes are acceptable in a tight scope.

## 4. GUI Is the Execution Contract

- Keep only the main window's top language/theme/font/settings bar and bottom execution button fixed. Reserve the bottom button for the main task. Scroll all other content vertically and preserve readable default table heights that users can adjust.
- Subject to the exceptions in section 10, execution must apply the visible GUI values captured at launch: selected rows, paths, names, languages, modes, commands, chapter bounds, codecs, and other options.
- Use the captured visible table order unless the GUI explicitly documents another ordering rule.
- Do not silently skip a selection or replace an explicit value with stale state, a global value, a default, a regenerated value, or an inference. Report an error if a selected row or option cannot execute. Infer values only when the user has not supplied them.
- Run long tasks outside the GUI thread, with consistent progress, cancellation, success, and error handling.

## 5. Preflight and Failure Handling

- Before starting a worker or writing outputs, check the request's paths, selections, required tools, ranges, mappings, command structure, and complete output plan for deterministic errors and collisions. Do not repeat expensive media probing or add restrictions without a confirmed rule.
- When scanning a folder, skip any disc that fails to load and report its path and the reason. Media-dependent failures discovered during execution must identify the affected source or row and fail clearly.
- Existing planned outputs are collisions unless a confirmed resumable workflow documents them as completed outputs. Report each permitted skip. Do not overwrite, rename, or reuse a colliding output, or change the planned path to bypass the collision.
- Check every external command's exit status. Prefer argument lists with `shell=False`; use a shell only when its syntax is required. Accept warning exit codes only when their meaning is documented or verified for that tool.
- Cleanup may remove only temporary or partial artifacts created by the current task, never pre-existing files. Preserve non-empty artifacts from a failed Encode row under unique non-final names, list them in the error report, and delete them only after that row's final output succeeds.
- In an Encode batch, request-wide safety failures, cancellation, and unsafe state stop the batch; an isolated row failure is recorded and later rows continue. Present one summary after worker cleanup instead of modal errors during the batch.

## 6. Layer Responsibilities

- Keep application code under `src/` and runtime assets in the top-level `resource/` directory. Store the standalone Windows updater in `tools/`.
- GUI/configuration: read current controls once at launch, normalize their representation without changing their meaning, perform deterministic preflight, and create a complete request. Use one explicit request object whenever practical.
- Worker: own the captured request, progress callback, cancellation state, and final success/error signaling. Do not read live GUI widgets after launch.
- Service: execute workflow and domain logic from plain Python data, without reading or reinterpreting Qt tables/widgets or consulting hidden global state.
- Domain/tool: perform reusable media calculations and explicit external-tool operations.
- Avoid mutable module-level workflow configuration. Share domain calculations and writing primitives without sharing stale workflow state.
- Do not supply the same setting through both a service attribute and a method argument.
- Mixin methods in `src/runtime/gui_runtime_split` and `src/runtime/services_split` must have declarations with matching signatures in `gui_base.py` and `service_base.py`, respectively.

## 7. i18n and User Documentation

- Application-authored user-visible text, including GUI labels, dialogs, progress, and terminal messages, must support English and Simplified Chinese. Update `resource/languages/English.txt` and `resource/languages/简体中文.txt` together, with one string per line.
- Line numbers identify strings across languages. Append new strings at the end of the files on matching lines. To remove a string, clear its line in every language file and leave the blank line in place. Never reuse a cleared line or renumber existing strings.
- Translate at the presentation boundary through `self.t(...)` or `translate_text(...)`. For dynamic text, translate a stable template before substituting values.
- Use one ASCII space between adjacent Chinese text and English words, abbreviations, or technical names in user-visible strings.
- Follow the [project documentation skill](../../.agents/skills/project-docs/SKILL.md). Decide whether to update documents based on their readers, purpose, and actual changes, keeping existing English and Chinese versions synchronized. README content must help users operate the software; link to implementation explanations elsewhere. Add no text for fixes within already documented behavior or changes that only improve implementation details.

## 8. File Format

- Use UTF-8 for source and documentation. New or modified text files must use CRLF, except shell scripts, which require LF to preserve shebangs and heredocs.
- Keep Markdown paragraphs on one line when practical; split prose only at complete sentence boundaries. Preserve structural line breaks in lists, tables, code blocks, diagrams, and similar constructs, with each list item on its own line.
- Do not introduce trailing whitespace or malformed encoding.

## 9. Tool Versions and Setup

- Source runs support systems and architectures where the required Python version and packages, plus the tools used by the selected feature, are available. See the [wiki](../wiki/Packages-and-System-Requirements.md) for the system and processor requirements of the setup scripts and packaged editions.
- Prefer portable APIs in shared application code. Enable desktop integrations where the desktop provides the required service.
- Use the latest version published by the official upstream for dependencies and bundled tools. Pin a version or commit only for a confirmed compatibility or other technical constraint.
- When a build needs only source code, prefer a tag or commit archive from the official Git repository. Use a complete upstream source distribution when the Git archive lacks required build inputs.
- Setup scripts must install every executable, library, and plugin used by their respective runtime. Source builds must explicitly enable every optional feature the application uses. Linux setup must check the build dependencies of Ubuntu, Debian and their derivatives and fail clearly if the requested capabilities cannot be installed. Keep hardware-dependent plugins installable on headless systems.
- Read tool paths from `config.json` in the application and in Desktop setup. Resolve relative paths against the configuration directory and use the same resolved paths for checks and execution. A configured tool path takes precedence over discovery. Pass the configured VapourSynth plugin directory to the tools that run the scripts.
- Resolve all four MKVToolNix executables under `MKVTOOLNIX_PATH`. Windows setup must install VSEdit into its own directory named `vsedit` and MKVToolNix into a directory named `mkvtoolnix`. Normalize these installation paths and write the resulting values back to the configuration used for setup.

## 10. Confirmed Product Constraints

Keep only product semantics and exceptions that are easy to misinterpret. Describe routine operations in user guides and implementation details in development documents.

- Prefer [disc navigation](../wiki/Blu-ray-Disc-Structure.md#how-the-automatic-main-playlist-estimate-works) for main playlists and episode order. Fall back to scoring without counting menu loops repeatedly. A selected disc with no selected feature supplies only extras.
- Identify tracks by STN category and ordinal within an MPLS, even across PID changes or gaps. Across playlists, compare sets of `(absolute M2TS path, PID)` pairs. Save the source MPLS and STN slot with each selection.
- Blu-ray Remux, Encode, Merge Subtitles and Add Chapters share episode ranges. Moving chapter marks leaves cuts and subtitle offsets unchanged. For shorter MKVs, omit out-of-range marks without rescaling.
- Back up, verify and restore only the byte ranges changed by in-place MKV edits. Undo must restore those bytes exactly.
- [Merging SPs](../wiki/Blu-ray-Disc-Structure.md#sp-tracks-and-mpls-hidden-tracks) requires a unique match. For series, prefer a whole playlist, then one episode. For movies, merge only same-disc commentary with an identical video timeline. Follow the main cuts and exclude duplicate tracks.
- [Missing track recovery](media-pipeline-and-tool-selection.md#3-track-aligned-remux-fallback) applies only to audio or subtitles partly recoverable after retries. Missing tracks, missing video segments and format conflicts remain errors.
- Never pad authored gaps or early audio endings. If any converted interval fails validation, keep the entire original track. Automatically remove only silent tracks or exact decoded duplicates and report each removal.
- Treat unknown Dolby Vision enhancement layers as FEL. Remux to P8.1 only if the residual survives. Otherwise keep P7. Encode must report discarded FEL residuals or incompatible HDR metadata.
- Preserve MKV presentation timestamps, video start offset and VPy frame correspondence. Skip automatic getnative and report it when the source height exceeds the configured limit.
- Resuming Encode from Remux may skip nonempty main and SP files, expected directories, external subtitles and companion files. Empty videos, wrong path types and duplicate outputs within a batch remain errors.

## 11. Testing and Change Reporting

- Do not add or modify test files for a bug fix unless it is both major and important. When a major feature or a refactoring warrants test changes, focus on critical, error-prone behavior.
- Keep the suite small: retain tests for critical calculations, track/timeline identity, output safety, and consequential failure handling. Do not cover every feature detail or add tests that merely check source strings, GUI layout, default values, or internal call forwarding. Assert behavior and results; consolidate repeated scenarios and remove unused fixtures.
- Mocked tool results verify application decisions, not media correctness. Audio/video synchronization, stream integrity, and actual encoder/muxer behavior require representative real-media checks.
- For ordinary changes, run only tests directly related to the changed behavior. Run the full suite only for a major refactoring, a broad functional change, or when focused results reveal a credible wider regression risk.
- For every change, run `git diff --check` and verify text-file encoding and line endings. Select other checks by scope: Python compilation/import smoke tests, relevant unit tests, `tools/check_i18n.py` for source-language/i18n changes, and `tools/check_split_contracts.py` for mixin/base changes.
- Full Blu-ray and MKV media are manual regression inputs, not CI fixtures. For any remaining real-media checks, specify what must be checked, what will be written, and whether disposable copies are required.
- At the end of each change batch, briefly report actual changes, important behavior changes, check results, and any necessary validation still outstanding. Scale detail to the scope of the change.
- Aim for one nonblank line of commit message, including the subject, per 200 lines of code added or deleted. A small change may need only a subject. Cover the main changes in the body, summarizing each distinct change once on its own line. For major refactorings, include the rationale and impact.
