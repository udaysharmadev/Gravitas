# Windows session lifecycle and job supervision

We traced three intermittent delegation failures to contention on the parent
session state. A child could miss its handoff, a timeout could look like
corrupt state, and a failed registration could let a child start as an
independent provisional session.

## Session locks

The Windows reproduction used concurrent writers, readers, and an external
reader holding a file with `FILE_SHARE_READ`. The original open failed with
a sharing violation. An existing one-byte lock file also changed the byte
affected by position-relative locks.

Gravitas now locks byte zero explicitly with `LockFileEx`. It allows shared
read, write and delete access to the file handle, then retries a read-only
open if another reader denies write access. The byte lock stays exclusive.
Acquisition has a five-second default timeout. The POSIX implementation uses
the same timeout for nonblocking `flock` retries.

A state update uses a unique temporary file and retries transient Windows
sharing failures during replacement. The post-invocation hook computes the
impact graph before taking the state lock. It merges new observations while
holding the lock so a concurrent child handoff survives the update.

## Delegation and recovery

When registration fails, the pre-tool hook denies delegation. A child with a
pending claim waits for the parent state to become available. If a handoff
fails on contention, the Stop hook records the reason and requests another
attempt. A cancelled or expired delegation may stop with an `UNVERIFIED`
reason and contributes no completion credit to its parent.

## Managed processes

Run `gravitas job probe` inside the host shell to inspect its Windows Job
Object policy. A shell with kill-on-close can terminate detached descendants
when it exits. Gravitas rejects a detached launch when it cannot establish
permission to leave that job. Process-tree supervision uses Windows Job
Objects where available and process groups on POSIX.

For a session in the current workspace, replace the session and job IDs below
with the values returned by the CLI.

```sh
gravitas job start --session-dir .gravitas/sessions/SESSION_ID -- python -m unittest discover -s tests
gravitas job status --session-dir .gravitas/sessions/SESSION_ID
gravitas job cancel --session-dir .gravitas/sessions/SESSION_ID --job-id JOB_ID
```

The supervisor records output and status under the session's `jobs` directory.
A cancellation request stays pending until the supervisor acknowledges it or
reconciliation confirms the process has exited. A running job blocks
completion. A successful job supplies no validator credit.

## Reproducing the checks

Run the Windows-specific tests on Windows. They cover zero-byte and legacy
one-byte locks, concurrent state updates, contention during handoff, process
tree cleanup and Job Object breakaway permissions.

```sh
python -m unittest tests.test_windows_session_lifecycle tests.test_windows_process_runtime
python -m unittest tests.test_child_lifecycle_reconciliation tests.test_delegation_governance
```
