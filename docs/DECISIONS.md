# Decisions

A dated log of decisions about the corpus and its policies, newest first. One
entry per decision: what was decided, and why, in a few lines. Earlier
decisions live in the corpus repository's commit history and merge requests.

## 2026-12-16

- **The site moves to century-arcade.org.** Saul has registered
  century-arcade.org, the address we wanted on 2026-11-06, so the Century
  Arcade site and this one move there: https://century-arcade.org/xd/.
  centuryarcade.org stays registered and redirects to the new addresses.
  Email at centuryarcade.org is unchanged.

## 2026-12-08

- **Hugging Face and Kaggle are postponed.** The plan of 2026-11-06 to
  publish datasets on Hugging Face and Kaggle is on hold until we have
  reviewed it more thoroughly. Meanwhile public derived data stays at
  xd.saul.pw/data, the public-domain sets stay in GitHub releases, and
  samples of modern puzzles are available on request under
  [ACCESS.md](ACCESS.md). See [DATASETS.md](DATASETS.md).

## 2026-11-06

- **The project home moves into the xd repository.** The policy documents
  and this site now live in `century-arcade/xd` under `docs/`, served at
  https://centuryarcade.org/xd/. `century-arcade/xdcorpus` is archived, with
  redirects to the new addresses. Reasons: one repository for the project;
  the xd repository already has the project's audience; and Saul prefers the
  address.
- **The Hugging Face organization is `century-arcade`**
  (https://huggingface.co/century-arcade), matching the GitHub organization
  and the domain.
- **The `puzzles-pre1965` release is under review.** The renewal check
  ([assessments/copyright-renewal-2026.md](assessments/copyright-renewal-2026.md))
  found the Times puzzles of 1942 to 1963 in that release still under
  copyright. The maintainers will decide the release's future in light of
  it; no decision yet.
- **A DOI through Zenodo.** The Zenodo record describes the corpus as a
  whole; its files are a snapshot of the xd repository, not the puzzles, and
  the corpus stays private. The record is under the MIT license, and the
  policy documents in `docs/` may also be used under CC-BY-4.0. Neither
  applies to the puzzles.
- **A statement on AI.** [AI.md](AI.md) says the corpus holds only
  human-made puzzles, discloses the maintainers' own use of AI tools, and
  proposes terms against using derived data or samples to generate
  crosswords for publication. Reason: concern in the crossword community,
  and publishing data on Hugging Face invites it to be consumed by models.
- **Clue and answer data stays public.** `xd-clues.zip` and
  `xd-metadata.zip` remain openly downloadable. Reason: they are already
  published, they do not let a puzzle be rebuilt, and withdrawing them would
  take away data researchers rely on. *(Saul's position.)* The rules for
  derived data are in [DATASETS.md](DATASETS.md).
- **Dataset venues.** Public derived data is published on Hugging Face,
  under one organization, and on Kaggle as an equal home: the same snapshots
  with the same card text, at the same time. The audience is researchers and
  hobbyist programmers alike. Hugging Face also holds the public-domain sets
  and the gated samples; Zenodo holds a record with a DOI for the corpus as a
  whole; GitHub releases keep the public-domain puzzle sets. Samples of
  modern puzzles stay available on request under [ACCESS.md](ACCESS.md), to
  hobbyists and researchers alike, so a gated Hugging Face dataset is the
  same process with a form. See [DATASETS.md](DATASETS.md).

## 2026-11-05

- **A public home for the project.** The corpus gets a public repository,
  `century-arcade/xdcorpus`, holding its policy documents, with the corpus
  itself staying private. Reason: the policies could not be shown to
  prospective contributors, users or institutions while they lived only in
  the private repository. COLLECTION.md and EDITORIAL.md move here; the
  operational documents (CONTRIBUTING.md, REVIEWING.md) stay with the corpus.
  *(Agreed by both maintainers 2026-11-05. The repository name follows the organization's existing unhyphenated names: xdformat, xdcontrib, xdtalk.)*
- **The name is "corpus", not "archive".** The corpus has been cited as the
  xd Crossword Corpus since 2019; "archive" describes the scans and originals
  (the Every Puzzle Project), while "corpus" describes the normalized research
  collection and matches its terms of use.
- **First preservation self-assessment.** Assessed against the Digital
  Preservation Coalition's Rapid Assessment Model, version 3. Results in
  [assessments/dpc-ram-2026.md](assessments/dpc-ram-2026.md). Priorities: a
  second copy of the source archives, a written access policy, a written
  preservation policy, and a yearly repeat.
- **Governance model.** Two maintainers decide; a small group of advisors is
  consulted yearly and has no vote; a successor custodian is to be named.
  See [GOVERNANCE.md](GOVERNANCE.md).
