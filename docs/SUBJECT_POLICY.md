# Enforce approved subject rules

A subject names what a memory is about. For example, a project may
require every `vendor/*/approval-status` memory to point to a live
register. A reviewed subject registry lets the store reject a value
capture that would freeze that status into a claim.

Enforcement requires **both** the `subject-registry` module and a
person-approved digest in the store configuration. Strict stores created
before this feature keep working. Until you approve a file, subjects
remain free-form and `doctor` and `lint` warn when the module is on.

## Activate or update

1. [Draft and test the rules](SUBJECT_REGISTRY.md). Save the reviewed
   candidate as `subjects.yaml` at the store root. Keep a copy of any
   previously approved file.
2. From the store directory run `tendmem subjects check`. Inspect the entire
   file, every uncovered record and the printed SHA-256. An empty list
   blocks every new subject.
3. Enable the module with `tendmem config set modules.subject-registry on`.
   Run `tendmem subjects request` and review `tendmem config get`.
4. In an interactive terminal run `tendmem config confirm REQUEST --confirm-as-person`
   with the printed request ID. Check the digest in the prompt before
   confirming. The kernel checks the file again after the prompt.
5. Run `tendmem doctor` and `tendmem lint`. Preserve the approved file
   alongside the store when you copy or clone it. Approval commits a
   configuration receipt. The rules file itself stays under your control.

A change to the approved file blocks affected writes until the matching
file returns or a person approves a new digest. For a smooth update, test
a separate candidate with `subjects check --file PATH` before replacing
the live file. To remove the binding, request
`tendmem config set subject_registry_sha256 none` and confirm the new
request. Turning off the module also needs approval. It retains the
digest for the next time you turn it on.

## What the store checks

| Operation | Effect |
| --- | --- |
| Capture, import and staging | Check subject, type and mode before writing. A sensitive capture is checked before sealing its private fields. |
| Inbox review and apply | Recheck the draft under the current policy, including after confirmation. Decline remains available. |
| Reviewed changes | Validate the resulting active memory. Retiring an older memory remains possible. |
| Restore | Check every incoming active record against the destination policy. An active sensitive stub has no visible subject, so a bound registry refuses that restore before publication. |
| Existing memories | Recall and expiry keep their normal rules. Lint warns on uncovered ordinary active subjects. No automatic rename or retraction occurs. |

Subject rules govern admission. They grant no read permission, evidence
authority or exemption from other profile checks. The store still relies
on local filesystem permissions and the configured principal. See the
[file-store trust model](../SECURITY.md).
