# Releases

## Publish a pre-release

An alpha or beta goes to PyPI so people can install a fixed version. It does
not claim any of the 1.0 gates below.

**Once, by the maintainer**

1. On PyPI, add a [pending trusted publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/):
   project `tendmemory`, owner `conorbronsdon`, repository `tendmemory`,
   workflow `publish.yml`, environment `pypi`. No token is created or stored.
2. In the repository settings, create the environment `pypi`. Add the
   maintainer as a required reviewer and allow only tags that match `v*`.
   Turn off "Allow administrators to bypass configured protection rules". If
   anyone else can push tags, also turn on "Prevent self-review".

**For each release**

1. In a pull request, set the version in `pyproject.toml`,
   `src/tendmemory/__init__.py`, `npm/package.json`
   (`python npm/check_version.py` checks them) and, in both places,
   [`server.json`](../server.json) (`pytest` checks it). Put the release
   date in the [changelog](../CHANGELOG.md).
2. After it merges and CI passes on `main`, tag that commit `v` plus the
   version, such as `v0.1.0a2`, and push the tag.
3. The [publish workflow](../.github/workflows/publish.yml) builds the
   package, installs the wheel in a clean environment and runs the packaged
   checks. It then waits for the maintainer to approve the upload.
4. Install the published version on a clean machine, then create the GitHub
   release from the tag, marked as a pre-release.
5. List that version in the [MCP registry](https://modelcontextprotocol.io/registry/quickstart):
   run `mcp-publisher login github`, then `mcp-publisher publish` beside
   `server.json`. The registry checks the `mcp-name` line in
   [PYPI.md](../PYPI.md) on PyPI, so this works only after the upload.

PyPI never accepts the same version twice. If a release is broken, yank it
and publish the next number.

# Checking the 1.0 release evidence

The [roadmap](ROADMAP.md#10-freeze-and-feedback) defines the exit criteria.
A passing unit test suite covers only part of them. Use this checklist to
collect evidence on the candidate commit and check the packet before a
maintainer reviews it. The checker never publishes, changes a version, reads
a store or contacts a service.

## 0.5 candidate review

Prepare the [candidate contract](ROADMAP.md#preparing-for-10-during-05)
before asking users to test it. Keep one evidence packet and use the
same revision for every comparison. A maintainer inspects the reports
through 0.5 and records a pass or failure for each check below in those
reports. Missing artifacts or failed checks keep the candidate open.

- In the database portability report, include a signed export, a rejected
  altered bundle and a successful recovery to a file store.
- In the client reports, list the proposed public interfaces and the
  behaviors that remain experimental. Exercise a value and a pointer
  before a source edit, after the edit, during an outage and after recovery.
  Record the returned content, exit or error status, and whether the
  caller withheld an action based on the old value.
- In the migration report, record the previous revision, rollback method
  and the outcome for open reviews and source checks.
- Include a dated review of the [deprecation policy](DEPRECATION.md),
  [pilot guide](PILOT.md) and [security boundaries](../SECURITY.md).
  List the disposition of every issue received and the retest result for
  each fix. If none arrived, record that explicitly. The minimum number
  of outside participants applies at 1.0.

The checker evaluates **1.0**. It does not separately grade this candidate
review. Leave final stability reports empty until the commitment is made.
A missing four-week cohort keeps 1.0 open while the 0.5 pilot proceeds.

## Start a private packet

From a clean Git checkout, point `PRIVATE` at a private directory outside
the checkout. Keep reports out of source control. Use a new file for each
candidate so that generating the template cannot overwrite earlier evidence.

```sh
python ci/release.py --template > "$PRIVATE/candidate.json"
python ci/release.py "$PRIVATE/candidate.json"
python ci/release.py --json "$PRIVATE/candidate.json"
```

Running `python ci/release.py` without a file shows the checklist with
nothing supplied. A missing report means the checker has no evidence for
that item. It says nothing about whether someone has done the work.

The template contains the current Git revision, a map of gates and an
empty participant list. Replace each null gate value with a report
reference. Every reference is an object with two fields.

| Field | Value |
| --- | --- |
| `file` | Relative path below the packet directory using letters A–Z or a–z, digits, dot, underscore, hyphen and forward slash. Use ordinary files without symlinks. |
| `sha256` | Lowercase SHA-256 hex digest of the exact file bytes. |

One report can cover multiple items. For example, calculate the digest of
a saved CI summary with Python.

```sh
python -c "import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())" "$PRIVATE/ci.txt"
```

Each report should identify its revision, method, result and reviewer,
with references to the underlying records. Use a redacted summary for
private evaluations. When the commit changes, review what still applies
and rerun affected checks before assembling the new packet.

## Collect the cumulative reports

Each gate corresponds to the **Done means** list for its release in the
[roadmap](ROADMAP.md). Check earlier gates on the same candidate and CI
matrix. Preserve results for failed arms as well as successful ones.

| Group | What the reviewer should find |
| --- | --- |
| 0.1 | Record conformance, file store checks, installation and adapters, three operating systems, a committed evaluation protocol, pinned correction and attack results, the private store shadow run, decisions and budgets. |
| 0.2 | The added store checks, CI impact behavior, release-blocker and attack runs, migration round trips and outstanding design decisions. |
| 0.3 | Restore portability, MCP and UI boundaries, and hot-set loading through each new runtime adapter. |
| 0.4 | Strict profile and index checks, adapters, both SDKs, curator cases, paired evaluation runs, scale budgets, published benchmark method and results, and the predecessor's migration link. |
| 0.5 | Database conformance, backend-specific tests, portable export and restore, attributable approvals and the identity decision. |
| 1.0 | Stable designations for the spec, both schemas, CLI and storage contract, publication of the [deprecation policy](DEPRECATION.md), and a [security review](../SECURITY.md) grounded in actual usage. |

## Record outside feedback

Add one object to `participants` per distinct outside user or team.
Count a team once. Use a pseudonymous alias and keep any identity mapping
separate. The report should attest to the period of real store use and the
backend used throughout it. Do not use account age or signup dates.

| Field | Value |
| --- | --- |
| `alias` | A unique identifier of 1–64 lowercase ASCII letters, digits, hyphens or underscores. |
| `outside` | Boolean `true` for an outside participant. |
| `backend` | `file` or `db-backend`. |
| `start`, `through` | First and latest confirmed dates of use on this backend in YYYY-MM-DD, in order, through today in UTC at the latest. |
| `report` | Report reference covering this usage and the completeness of the feedback list. |
| `issues` | Array of format and CLI issues. Use an empty array only when there are none. |

For each issue supply a `triage` report reference and a boolean `breaking`.
If true, include `change` and `migration` references documenting the landed
change and tested migration. All reported issues count for triage, even for
participants still inside their first four weeks.

At least five distinct outside participants must each have 28 elapsed days
of use. At least one of those five or more must have that period on
`db-backend`. A later move from files to the database starts a new database
observation period.

## Interpret the result

- **Exit 0** means the packet is structurally complete. The checker matched
  HEAD, checked file digests, counted qualifying intervals and checked the
  references for required decisions.
- **Exit 1** means evidence is incomplete or inconsistent. Participant and
  issue numbers in the diagnostics start at one.
- **Exit 2** means the packet could not be read, its top-level structure is
  invalid or the candidate Git revision is unavailable.

A digest detects changed bytes. It cannot authenticate an author or judge
a report. A maintainer still checks actual results, independence of the
cohort, completeness of feedback, publication and applicability to the
candidate, including any uncommitted changes. Keep the release open until
the [exit criteria](ROADMAP.md#10-freeze-and-feedback) hold.
